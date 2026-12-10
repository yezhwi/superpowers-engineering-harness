"""Fixed-purpose maintenance directory publication primitives, not a generic API.

Fixed-directory preparation, ordered publication and reverse-only recovery use
strict v4 raw records and physical identity checks. Caller owns domain authority
and the continuous publication lock. Previews must never call mutating functions.
Native recovery dispatch and domain maintenance integration are not wired here;
ordinary v1/v2 and storage v3 remain separate.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import stat
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Literal
from uuid import uuid4

from . import publication_fs as fs


def _unsupported() -> None:
    raise fs.PublicationUnsupported("PUBLICATION_DIRECTORY_UNSUPPORTED")


def _probe_directory_identity(parent: int, name: str, device: int) -> tuple[int, int]:
    """Reopen one owned empty probe directory without following replacements."""
    descriptor = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC,
                         dir_fd=parent)
    try:
        opened = os.fstat(descriptor)
        named = os.stat(name, dir_fd=parent, follow_symlinks=False)
        identity = opened.st_dev, opened.st_ino
        if (not stat.S_ISDIR(opened.st_mode) or not stat.S_ISDIR(named.st_mode)
                or identity != (named.st_dev, named.st_ino) or opened.st_dev != device
                or os.listdir(descriptor)):
            _unsupported()
        fs.sync_directory(descriptor)
    except BaseException as error:
        try:
            os.close(descriptor)
        except OSError:
            error.add_note("PUBLICATION_DIRECTORY_PROBE_CLOSE_FAILED")
        raise
    else:
        os.close(descriptor)
    return identity


def _require_probe_state(parent, names, location, identities, device):
    expected = {names[location], names[1]}
    if set(os.listdir(parent)) != expected:
        _unsupported()
    if (_probe_directory_identity(parent, names[location], device) != identities[0]
            or _probe_directory_identity(parent, names[1], device) != identities[1]):
        _unsupported()


def check_owned_directory_capabilities(private_capability_fd: int) -> None:
    """Verify occupied refusal and same-inode A→C→A, retaining all objects.

    This does not establish a publication lock, private-storage provenance or
    crash durability. Those are the prepare/publish owner's separate obligations.
    """
    info = os.fstat(private_capability_fd)
    if not stat.S_ISDIR(info.st_mode) or os.listdir(private_capability_fd):
        _unsupported()
    fs._native()  # Refuse an unavailable ABI before preparing any probe object.
    names = tuple(f".directory-cap-{uuid4().hex}-{suffix}" for suffix in ("a", "b", "c"))
    identities = []
    for name in names[:2]:
        os.mkdir(name, mode=0o700, dir_fd=private_capability_fd)
        identity = _probe_directory_identity(private_capability_fd, name, info.st_dev)
        fs.sync_directory(private_capability_fd)
        identities.append(identity)
    try:
        fs.move_noreplace(private_capability_fd, names[0], private_capability_fd, names[1])
    except FileExistsError:
        pass
    else:
        _unsupported()
    fs.sync_directory(private_capability_fd)
    _require_probe_state(private_capability_fd, names, 0, identities, info.st_dev)
    fs.move_noreplace(private_capability_fd, names[0], private_capability_fd, names[2])
    fs.sync_directory(private_capability_fd)
    _require_probe_state(private_capability_fd, names, 2, identities, info.st_dev)
    fs.move_noreplace(private_capability_fd, names[2], private_capability_fd, names[0])
    fs.sync_directory(private_capability_fd)
    _require_probe_state(private_capability_fd, names, 0, identities, info.st_dev)


DirectoryBefore = Literal["absent"] | tuple[int, int]


def _prepare_blocked() -> OSError:
    return OSError("TRANSACTION_RECOVERY_BLOCKED: owned-directory preparation conflict; objects retained")


def _fd_identity(fd):
    info = os.fstat(fd)
    if not stat.S_ISDIR(info.st_mode):
        raise _prepare_blocked()
    return info.st_dev, info.st_ino


def _new_private_child(parent, name):
    from .publication_journal import open_child_directory

    os.mkdir(name, mode=0o700, dir_fd=parent)
    fs.sync_directory(parent)
    descriptor = open_child_directory(parent, name)
    try:
        fs.sync_directory(descriptor)
    except BaseException as error:
        try:
            os.close(descriptor)
        except OSError:
            error.add_note("PUBLICATION_OWNED_DIRECTORY_CLOSE_FAILED")
        raise
    return descriptor


class PreparedOwnedDirectory:
    """Context-bound private facts, not a publication or authorization receipt."""

    __slots__ = ("_closed", "_consumed", "_directory_permissions", "_fds", "_identities", "_identity",
                 "_initial", "_journal", "_mode", "_operation_id", "_process", "_publication_id", "_root", "_sources", "_staged", "_thread")

    def __init__(self, root, publication_id, operation_id, mode, fds):
        self._root = root
        self._publication_id = publication_id
        self._operation_id = operation_id
        self._mode = mode
        self._fds = fds
        self._identities = {key: _fd_identity(fd) for key, fd in fds.items()}
        self._identity = self._identities["directory"]
        self._directory_permissions = stat.S_IMODE(os.fstat(fds["directory"]).st_mode)
        self._thread = threading.get_ident()
        self._process = os.getpid()
        self._closed = False
        self._consumed = False
        self._staged = {}
        self._sources = None
        self._initial = None
        self._journal = None

    def _check(self):
        from .transaction_recovery import require_publication_lock

        if self._closed or os.getpid() != self._process or threading.get_ident() != self._thread:
            raise _prepare_blocked()
        require_publication_lock(self._root)
        if self._journal is not None:
            self._journal._check()
            return
        named_root = fs.open_directory(self._root)
        try:
            if _fd_identity(named_root) != self._identities["root"]:
                raise _prepare_blocked()
        except BaseException as error:
            try:
                os.close(named_root)
            except OSError:
                error.add_note("PUBLICATION_OWNED_DIRECTORY_CLOSE_FAILED")
            raise
        else:
            os.close(named_root)
        bindings = [("root", "findings", "findings"), ("root", ".transactions", "active"),
                    ("root", ".publication-retained", "retained"),
                    ("retained", self._publication_id, "slots"),
                    ("slots", "capability", "capability"),
                    ("capability", "files", "file_capability"),
                    ("capability", "directories", "directory_capability")]
        bindings.append(("slots", "directory", "directory") if self._mode == "create"
                        else ("root", "proof-maintenance", "directory"))
        for parent, name, member in bindings:
            named = os.stat(name, dir_fd=self._fds[parent], follow_symlinks=False)
            if (not stat.S_ISDIR(named.st_mode)
                    or (named.st_dev, named.st_ino) != self._identities[member]
                    or _fd_identity(self._fds[member]) != self._identities[member]):
                raise _prepare_blocked()
        expected_slots = {"capability", "directory"} if self._mode == "create" else {"capability"}
        expected_active = set() if self._initial is None else {self._publication_id + ".json"}
        if (set(os.listdir(self._fds["slots"])) != expected_slots | set(self._staged)
                or set(os.listdir(self._fds["capability"])) != {"files", "directories"}
                or set(os.listdir(self._fds["active"])) != expected_active):
            raise _prepare_blocked()
        from .publication_journal import observe_member

        for name, expected in self._staged.items():
            if observe_member(self._fds["slots"], name) != expected:
                raise _prepare_blocked()
        if self._initial is not None and observe_member(self._fds["active"], self._publication_id + ".json") != self._initial:
            raise _prepare_blocked()
        if self._sources is not None:
            finding_name, original = self._sources
            if (observe_member(self._fds["findings"], finding_name) != original
                    or (self._mode == "existing"
                        and observe_member(self._fds["directory"], self._operation_id + ".json") is not None)):
                raise _prepare_blocked()
        if self._mode == "create":
            try:
                os.stat("proof-maintenance", dir_fd=self._fds["root"], follow_symlinks=False)
            except FileNotFoundError:
                pass
            else:
                raise _prepare_blocked()
            if (os.listdir(self._fds["directory"])
                    or stat.S_IMODE(os.fstat(self._fds["directory"]).st_mode) != self._directory_permissions):
                raise _prepare_blocked()

    @property
    def publication_id(self) -> str:
        self._check()
        return self._publication_id

    @property
    def directory_identity(self) -> tuple[int, int]:
        self._check()
        return self._identity

    @property
    def mode(self) -> Literal["create", "existing"]:
        self._check()
        return self._mode


def _close_preparation(fds, prepared):
    primary = sys.exception()
    if prepared is not None:
        prepared._closed = True
    failures = []
    for descriptor in reversed(tuple(fds.values())):
        try:
            os.close(descriptor)
        except OSError as error:
            failures.append(error)
    if failures:
        if primary is not None:
            primary.add_note("PUBLICATION_OWNED_DIRECTORY_CLOSE_FAILED")
        else:
            raise failures[0]


@contextmanager
def prepare_owned_directory(root: Path, *, maintenance_operation_id: str,
                            directory_before: DirectoryBefore) -> Iterator[PreparedOwnedDirectory]:
    """Allocate only retained private objects, with no active v4 journal yet.

    Requires an authorized apply caller holding the publication lock throughout
    the context. No dry-run entry or implicit recovery is provided here.
    """
    from .publication_journal import open_child_directory
    from .transaction_recovery import (
        require_no_pending_publications,
        require_publication_lock,
    )

    root = Path(root).absolute()
    if (root.name != ".harness" or ".." in root.parts
            or not isinstance(maintenance_operation_id, str)
            or re.fullmatch(r"[0-9a-f]{32}", maintenance_operation_id) is None):
        raise _prepare_blocked()
    if type(directory_before) is str and directory_before == "absent":
        mode = "create"
    elif (type(directory_before) is tuple and len(directory_before) == 2
          and all(type(part) is int for part in directory_before)
          and directory_before[0] >= 0 and directory_before[1] > 0):
        mode = "existing"
    else:
        raise _prepare_blocked()
    require_publication_lock(root)
    require_no_pending_publications(root)
    fds, prepared = {}, None
    try:
        fds["root"] = fs.open_directory(root)
        fds["findings"] = open_child_directory(fds["root"], "findings")
        try:
            before = os.stat("proof-maintenance", dir_fd=fds["root"], follow_symlinks=False)
        except FileNotFoundError:
            before = None
        if mode == "create":
            if before is not None:
                raise _prepare_blocked()
        else:
            if (before is None or not stat.S_ISDIR(before.st_mode)
                    or (before.st_dev, before.st_ino) != directory_before):
                raise _prepare_blocked()
            fds["directory"] = open_child_directory(fds["root"], "proof-maintenance")
            if _fd_identity(fds["directory"]) != directory_before:
                raise _prepare_blocked()
        fds["active"] = open_child_directory(fds["root"], ".transactions", create=True)
        if os.listdir(fds["active"]):
            raise _prepare_blocked()
        fds["retained"] = open_child_directory(fds["root"], ".publication-retained", create=True)
        publication_id = uuid4().hex
        fds["slots"] = _new_private_child(fds["retained"], publication_id)
        fds["capability"] = _new_private_child(fds["slots"], "capability")
        fds["file_capability"] = _new_private_child(fds["capability"], "files")
        fds["directory_capability"] = _new_private_child(fds["capability"], "directories")
        if mode == "create":
            fds["directory"] = _new_private_child(fds["slots"], "directory")
            if os.listdir(fds["directory"]):
                raise _prepare_blocked()
        if any(_fd_identity(fd)[0] != _fd_identity(fds["root"])[0] for fd in fds.values()):
            _unsupported()
        fs.check_capabilities(fds["file_capability"])
        check_owned_directory_capabilities(fds["directory_capability"])
        prepared = PreparedOwnedDirectory(root, publication_id, maintenance_operation_id, mode, fds)
        prepared._check()
        yield prepared
        prepared._check()
    finally:
        _close_preparation(fds, prepared)


def _sync_owned_file(parent, name, expected):
    from .publication_journal import child_identity

    descriptor = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=parent)
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or [info.st_dev, info.st_ino] != expected:
            raise _journal_blocked()
        os.fsync(descriptor)
        if child_identity(parent, name) != expected:
            raise _journal_blocked()
    except BaseException as error:
        try:
            os.close(descriptor)
        except OSError:
            error.add_note("PUBLICATION_OWNED_DIRECTORY_CLOSE_FAILED")
        raise
    else:
        os.close(descriptor)


class _OwnedDirectoryOperation:
    """One invocation's pinned phase owner; recovery instances cannot apply."""

    def __init__(self, root, snapshot, fds, *, prepared=None):
        self.root, self.snapshot, self.fds = root, snapshot, fds
        self.prepared = prepared
        self.process, self.thread = os.getpid(), threading.get_ident()
        self.identities = {name: list(_fd_identity(fd)) for name, fd in fds.items()}
        self.commit_started = False

    def _check(self):
        if (self.process != os.getpid() or self.thread != threading.get_ident()
                or (self.prepared is not None and self.prepared._closed)):
            raise _journal_blocked()
        current = _capture_owned_journal(self.root, self.snapshot["operation_path"])
        if ({key: value for key, value in current.items() if key != "side"}
                != {key: value for key, value in self.snapshot.items() if key != "side"}
                or any(list(_fd_identity(fd)) != self.identities[name] for name, fd in self.fds.items())):
            raise _journal_blocked()
        if (self.prepared is not None and self.prepared._mode == "create"
                and stat.S_IMODE(os.fstat(self.fds["directory"]).st_mode) != self.prepared._directory_permissions):
            raise _journal_blocked()
        return current["side"]

    def _save(self, document):
        self._check()
        self.snapshot = _append_owned_frame(self.root, self.snapshot, document)

    def _state(self, state):
        document = copy.deepcopy(self.snapshot["document"])
        document["state"] = state
        self._save(document)

    def _sync(self):
        from .publication_journal import observe_member

        self._check()
        document = self.snapshot["document"]
        for parent, name in [("slots", "event"), ("slots", "finding"),
                             ("directory", document["maintenance_operation_id"] + ".json"),
                             ("findings", Path(document["members"][1]["path"]).name)]:
            observed = observe_member(self.fds[parent], name)
            if observed is not None:
                _sync_owned_file(self.fds[parent], name, observed[0])
        for name in ("directory", "slots", "findings", "root"):
            fs.sync_directory(self.fds[name])
        self._check()

    def _intent(self, role, direction):
        document = copy.deepcopy(self.snapshot["document"])
        before, after = _intent_positions(document, role, direction)
        document["intent"] = {"member": role, "direction": direction, "before": before, "after": after}
        self._save(document)

    def _move(self):
        if self._check() != "before":
            raise _journal_blocked()
        intent = self.snapshot["document"]["intent"]
        role, direction = intent["member"], intent["direction"]
        if direction == "forward" and self.prepared is None:
            raise _journal_blocked()
        if role == "directory":
            parent, name = "root", "proof-maintenance"
        elif role == "event":
            parent, name = "directory", self.snapshot["document"]["maintenance_operation_id"] + ".json"
        else:
            parent, name = "findings", Path(self.snapshot["document"]["members"][1]["path"]).name
        if role == "finding":
            fs.exchange(self.fds["slots"], role, self.fds[parent], name)
        elif direction == "forward":
            fs.move_noreplace(self.fds["slots"], role, self.fds[parent], name)
        else:
            fs.move_noreplace(self.fds[parent], name, self.fds["slots"], role)
        if self._check() != "after":
            raise _journal_blocked()
        self._sync()
        self._settle()

    def _settle(self):
        side = self._check()
        intent = self.snapshot["document"]["intent"]
        if intent is None:
            return
        self._sync()  # Also required when a previously executed move is discovered.
        document = copy.deepcopy(self.snapshot["document"])
        if side == "after":
            member = dict(_journal_objects(document))[intent["member"]]
            member["progress"] = "APPLIED" if intent["direction"] == "forward" else "RESTORED"
        document["intent"] = None
        self._save(document)

    def apply(self):
        if self.prepared is None or self.snapshot["document"]["state"] != "PREPARED":
            raise _journal_blocked()
        self._state("APPLYING")
        for role, _ in _journal_objects(self.snapshot["document"]):
            self._intent(role, "forward")
            self._move()
        self._state("VALIDATING")

    def commit(self, outcome):
        if self.snapshot["document"]["state"] != "VALIDATING":
            raise _journal_blocked()
        self._sync()
        document = copy.deepcopy(self.snapshot["document"])
        document["state"] = "COMMITTED"
        self.commit_started = True
        durability = {}
        try:
            self.snapshot = _append_owned_frame(self.root, self.snapshot, document, _durability=durability)
        finally:
            outcome.committed = durability.get("durable", False)
        self.finish()

    def abort(self):
        state = self.snapshot["document"]["state"]
        if state == "COMMITTED" or self.commit_started:
            raise _journal_blocked()
        if state != "ABORTED":
            self._settle()
            if self.snapshot["document"]["state"] != "ABORTING":
                self._state("ABORTING")
            for role, member in reversed(_journal_objects(self.snapshot["document"])):
                if member["progress"] == "APPLIED":
                    self._intent(role, "abort")
                    self._move()
            self._sync()
            self._state("ABORTED")
        self.finish()

    def finish(self):
        from .publication_journal import observe_member

        self._check()
        if self.snapshot["document"]["state"] not in {"COMMITTED", "ABORTED"}:
            raise _journal_blocked()
        if "active.json" in self.snapshot["records"]:
            return
        self._sync()
        if "manifest.json" not in self.snapshot["records"]:
            raw = json.dumps(self.snapshot["document"], sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
            temporary = ".record-" + uuid4().hex + ".tmp"
            pin = _write_exclusive_owned_file(self.fds["slots"], temporary, raw)
            _inspect_owned_layout(self.root, self.snapshot["document"], initial=self.snapshot["initial"],
                                  records=self.snapshot["records"], pending={temporary: pin})
            fs.move_noreplace(self.fds["slots"], temporary, self.fds["slots"], "manifest.json")
            fs.sync_directory(self.fds["slots"])
            if observe_member(self.fds["slots"], "manifest.json") != pin:
                raise _journal_blocked()
            current = _capture_owned_journal(self.root, self.snapshot["operation_path"])
            if (current["initial"] != self.snapshot["initial"] or current["document"] != self.snapshot["document"]
                    or current["records"] != {**self.snapshot["records"], "manifest.json": pin}):
                raise _journal_blocked()
            self.snapshot = current
        self._check()
        identifier = self.snapshot["document"]["id"]
        fs.move_noreplace(self.fds["active"], identifier + ".json", self.fds["slots"], "active.json")
        for name in ("slots", "active", "root"):
            fs.sync_directory(self.fds[name])
        retired = self.root / ".publication-retained" / identifier / "active.json"
        current = _capture_owned_journal(self.root, retired)
        if (current["initial"] != self.snapshot["initial"] or current["document"] != self.snapshot["document"]
                or current["records"] != {**self.snapshot["records"], "active.json": self.snapshot["initial"]}):
            raise _journal_blocked()
        self.snapshot = current


def publish_owned_directory(prepared, artifacts, *, expected_sources,
                            expected_finding_identity: tuple[int, int], after_publish, outcome):
    """One fixed-purpose original apply; preserve primary failures and objects."""
    from .transaction import PublicationOutcome

    if type(outcome) is PublicationOutcome:
        outcome.committed = False
    if type(prepared) is not PreparedOwnedDirectory or type(outcome) is not PublicationOutcome or not callable(after_publish):
        raise _prepare_blocked()
    prepared._check()
    if prepared._consumed or prepared._journal is not None:
        raise _prepare_blocked()
    document = _prepare_initial_journal(prepared, artifacts, expected_sources=expected_sources,
                                        expected_finding_identity=expected_finding_identity)
    root = prepared._root
    snapshot = _capture_owned_journal(root, root / ".transactions" / (document["id"] + ".json"))
    if snapshot["initial"] != prepared._initial or snapshot["sequence"] != 0:
        raise _journal_blocked()
    operation = _OwnedDirectoryOperation(root, snapshot, prepared._fds, prepared=prepared)
    prepared._journal = operation
    try:
        operation.apply()
        after_publish()
        operation._check()
        operation.commit(outcome)
    except BaseException as primary:
        if not operation.commit_started and operation.snapshot["document"]["state"] not in {"COMMITTED", "ABORTED"}:
            try:
                operation.abort()
            except BaseException:  # noqa: BLE001 - Keep primary; uncertain objects remain pending.
                primary.add_note("PUBLICATION_ABORT_FAILED: recovery required; objects retained")
        raise


def recover_owned_directory(root, operation_path):
    """Explicit, continuous-lock recovery: settle facts, then only abort/retire."""
    from .publication_journal import child_identity, open_child_directory
    from .storage.layout import require_custom_root_admission, require_layout_admission
    from .transaction_recovery import require_publication_lock

    root = Path(root).absolute()
    require_publication_lock(root)
    require_custom_root_admission(root)
    require_layout_admission(root)
    snapshot = _capture_owned_journal(root, operation_path)
    document = snapshot["document"]
    fds = {}
    try:
        fds["root"] = fs.open_directory(root)
        fds["active"] = open_child_directory(fds["root"], ".transactions")
        fds["retained"] = open_child_directory(fds["root"], ".publication-retained")
        fds["slots"] = open_child_directory(fds["retained"], document["id"])
        fds["findings"] = open_child_directory(fds["root"], "findings")
        canonical = child_identity(fds["root"], "proof-maintenance")
        parent, name = (("root", "proof-maintenance") if canonical is not None else ("slots", "directory"))
        fds["directory"] = open_child_directory(fds[parent], name)
        expected = {"root": document["root"], **document["storage"], "findings": document["parents"]["findings"],
                    "directory": document["directory"].get("candidate", document["directory"]["before"])}
        if any(list(_fd_identity(fd)) != expected[key] for key, fd in fds.items()):
            raise _journal_blocked()
        operation = _OwnedDirectoryOperation(root, snapshot, fds)
        if document["state"] in {"COMMITTED", "ABORTED"}:
            operation.finish()
        else:
            operation.abort()
    finally:
        _close_preparation(fds, None)



def _write_exclusive_owned_file(parent, name, content):
    """Exclusive synced file; callers own phase/namespace admission and parents."""
    from .publication_journal import observe_member

    opened = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                     0o600, dir_fd=parent)
    try:
        stream = os.fdopen(opened, "wb")
    except BaseException as error:
        try:
            os.close(opened)
        except OSError:
            error.add_note("PUBLICATION_OWNED_DIRECTORY_CLOSE_FAILED")
        raise
    try:
        info = os.fstat(stream.fileno())
        expected = ([info.st_dev, info.st_ino], hashlib.sha256(content).hexdigest())
        stream.write(content)
        stream.flush()
        os.fsync(stream.fileno())
    except BaseException as error:
        try:
            stream.close()
        except OSError:
            error.add_note("PUBLICATION_OWNED_DIRECTORY_CLOSE_FAILED")
        raise
    else:
        stream.close()
    if observe_member(parent, name) != expected:
        raise _prepare_blocked()
    return expected


def _write_private_payload(prepared, name, content):
    """Exclusive candidate creation; retain partial/unknown bytes on any failure."""
    prepared._check()
    slots = prepared._fds["slots"]
    expected = _write_exclusive_owned_file(slots, name, content)
    prepared._staged[name] = expected
    fs.sync_directory(slots)
    prepared._check()
    return expected


def _initial_document(prepared, artifacts):
    directory = {"path": "proof-maintenance", "mode": prepared._mode}
    if prepared._mode == "create":
        directory.update(before=None, candidate=list(prepared._identity), slot="directory", progress="PREPARED")
    else:
        directory["before"] = list(prepared._identity)
    members = []
    for index, artifact in enumerate(artifacts):
        role = "event" if index == 0 else "finding"
        candidate, after = prepared._staged[role]
        original = prepared._sources[1] if index else None
        members.append({"path": artifact.relative_path, "parent": "directory" if index == 0 else "findings",
                        "slot": role, "before": None if original is None else original[1], "after": after,
                        "original": None if original is None else original[0], "candidate": candidate,
                        "progress": "PREPARED"})
    return {"version": 4, "kind": "publication_owned_directory", "purpose": "finding_proof_maintenance",
            "id": prepared._publication_id, "maintenance_operation_id": prepared._operation_id,
            "root": list(prepared._identities["root"]), "root_path": str(prepared._root),
            "storage": {key: list(prepared._identities[key]) for key in
                        ("active", "retained", "slots", "capability", "file_capability", "directory_capability")},
            "parents": {"findings": list(prepared._identities["findings"])}, "directory": directory,
            "members": members, "state": "PREPARED", "intent": None}


def _prepare_initial_journal(prepared, artifacts, *, expected_sources,
                             expected_finding_identity: tuple[int, int]):
    """Private publish seam: freeze two candidates and durable PREPARED only.

    The fixed-purpose publish owner supplies validated prepared inputs. This seam
    performs no forward actions; failed attempts consume the handle and never
    trigger retry or cleanup here.
    """
    from .publication_journal import observe_member
    from .transaction import StagedArtifact

    if type(prepared) is not PreparedOwnedDirectory:
        raise _prepare_blocked()
    prepared._check()
    if prepared._consumed:
        raise _prepare_blocked()
    if (type(artifacts) is not tuple or len(artifacts) != 2
            or any(type(artifact) is not StagedArtifact or type(artifact.content) is not bytes
                   or type(artifact.relative_path) is not str or type(artifact.replace) is not bool
                   for artifact in artifacts)):
        raise _prepare_blocked()
    event, finding = artifacts
    if (event.relative_path != f"proof-maintenance/{prepared._operation_id}.json"
            or not finding.relative_path.startswith("findings/") or not finding.relative_path.endswith(".yaml")
            or any(char in finding.relative_path[9:] for char in ("/", "\\", "\x00"))
            or type(expected_sources) is not dict or set(expected_sources) != {event.relative_path, finding.relative_path}
            or expected_sources[event.relative_path] is not None or type(expected_sources[finding.relative_path]) is not bytes
            or type(expected_finding_identity) is not tuple
            or not _journal_identity(list(expected_finding_identity))):
        raise _prepare_blocked()
    prepared._consumed = True
    original = observe_member(prepared._fds["findings"], Path(finding.relative_path).name)
    if (original is None or original[0] != list(expected_finding_identity)
            or original[1] != hashlib.sha256(expected_sources[finding.relative_path]).hexdigest()):
        raise _prepare_blocked()
    prepared._sources = (Path(finding.relative_path).name, original)
    prepared._check()
    for role, artifact in zip(("event", "finding"), artifacts, strict=True):
        _write_private_payload(prepared, role, artifact.content)
    document = _initial_document(prepared, artifacts)
    _validate_manifest(document)
    raw = json.dumps(document, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    temporary = ".initial-" + uuid4().hex + ".tmp"
    expected = _write_private_payload(prepared, temporary, raw)
    prepared._check()
    fs.move_noreplace(prepared._fds["slots"], temporary, prepared._fds["active"], prepared._publication_id + ".json")
    prepared._staged.pop(temporary)
    prepared._initial = expected
    fs.sync_directory(prepared._fds["slots"])
    fs.sync_directory(prepared._fds["active"])
    fs.sync_directory(prepared._fds["root"])
    prepared._check()
    return copy.deepcopy(document)


def _append_owned_frame(root, snapshot, after, *, _durability=None):
    """Append one checked metadata edge; no canonical moves/callback/retirement.

    A publication/recovery owner must separately enforce direction, synchronize
    actual moved members and complete domain checks. This primitive is not such
    an owner and no CLI reaches it. Failures never trigger retry or compensation.
    """
    from .publication_journal import observe_member, open_child_directory
    from .transaction_recovery import require_publication_lock

    root = Path(root).absolute()
    require_publication_lock(root)
    if _durability is not None:
        if type(_durability) is not dict:
            raise _journal_blocked()
        _durability["durable"] = False
    if (not _journal_keys(snapshot, {"operation_path", "initial", "document", "records", "sequence", "previous", "side"})
            or type(snapshot["operation_path"]) is not str):
        raise _journal_blocked()
    snapshot, after = copy.deepcopy(snapshot), copy.deepcopy(after)
    current = _capture_owned_journal(root, snapshot["operation_path"])
    if ({key: value for key, value in current.items() if key != "side"}
            != {key: value for key, value in snapshot.items() if key != "side"}):
        raise _journal_blocked()
    if current["document"]["state"] in {"COMMITTED", "ABORTED"}:
        raise _journal_blocked()
    _transition_manifest(current["document"], after)
    _inspect_owned_layout(root, after, initial=current["initial"], records=current["records"])
    sequence = current["sequence"] + 1
    if sequence > 99999999:
        raise _journal_blocked()  # Exact eight-digit on-disk frame namespace.
    name = f"state-{sequence:08d}.json"
    frame = {"version": 4, "sequence": sequence, "previous": current["previous"], "operation": after}
    raw = json.dumps(frame, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    temporary = ".record-" + uuid4().hex + ".tmp"
    fds = {}
    try:
        fds["root"] = fs.open_directory(root)
        fds["retained"] = open_child_directory(fds["root"], ".publication-retained")
        fds["slots"] = open_child_directory(fds["retained"], current["document"]["id"])
        for key, descriptor in fds.items():
            expected = after["root"] if key == "root" else after["storage"][key]
            if list(_fd_identity(descriptor)) != expected:
                raise _journal_blocked()
        pin = _write_exclusive_owned_file(fds["slots"], temporary, raw)
        _inspect_owned_layout(root, after, initial=current["initial"], records=current["records"],
                              pending={temporary: pin})
        fs.move_noreplace(fds["slots"], temporary, fds["slots"], name)
        fs.sync_directory(fds["slots"])
        if observe_member(fds["slots"], name) != pin:
            raise _journal_blocked()
        if _durability is not None:
            _durability["durable"] = True
        captured = _capture_owned_journal(root, snapshot["operation_path"])
        expected_records = {**current["records"], name: pin}
        if (captured["sequence"] != sequence or captured["previous"] != pin[1]
                or captured["document"] != after or captured["records"] != expected_records
                or captured["initial"] != current["initial"]):
            raise _journal_blocked()
        return captured
    finally:
        _close_preparation(fds, None)


def _read_owned_record(parent, name):
    """Capture strict no-follow regular-file raw bytes and their exact inode."""
    from .publication_journal import child_identity

    descriptor = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=parent)
    try:
        stream = os.fdopen(descriptor, "rb")
    except BaseException as error:
        try:
            os.close(descriptor)
        except OSError:
            error.add_note("PUBLICATION_OWNED_DIRECTORY_CLOSE_FAILED")
        raise
    try:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise _journal_blocked()
        raw = stream.read()
        identity = [info.st_dev, info.st_ino]
        if child_identity(parent, name) != identity:
            raise _journal_blocked()
    except BaseException as error:
        try:
            stream.close()
        except OSError:
            error.add_note("PUBLICATION_OWNED_DIRECTORY_CLOSE_FAILED")
        raise
    else:
        stream.close()
    return raw, (identity, hashlib.sha256(raw).hexdigest())


def _capture_owned_journal(root, operation_path):
    """Capture/replay one exact active or retired v4 operation, without writes.

    Authentication here means structural/raw-chain/physical identity consistency,
    not signed provenance or permission. Invocation owners must retain/compare
    returned pins to detect a later replacement of an otherwise valid history.
    """
    from .publication_journal import open_child_directory
    from .transaction_recovery import require_publication_lock

    root, operation_path = Path(root).absolute(), Path(operation_path).absolute()
    require_publication_lock(root)
    retired = operation_path.name == "active.json"
    identifier = operation_path.parent.name if retired else operation_path.stem
    expected_path = (root / ".publication-retained" / identifier / "active.json" if retired
                     else root / ".transactions" / (identifier + ".json"))
    if not _journal_hex(identifier, 32) or operation_path != expected_path:
        raise _journal_blocked()
    fds = {}
    try:
        fds["root"] = fs.open_directory(root)
        fds["active"] = open_child_directory(fds["root"], ".transactions")
        fds["retained"] = open_child_directory(fds["root"], ".publication-retained")
        fds["slots"] = open_child_directory(fds["retained"], identifier)
        raw, initial = _read_owned_record(fds["slots"] if retired else fds["active"], operation_path.name)
        document = _decode_initial_manifest(raw)
        if (document["id"] != identifier or document["root_path"] != str(root)
                or list(_fd_identity(fds["root"])) != document["root"]
                or any(list(_fd_identity(fds[key])) != document["storage"][key]
                       for key in ("active", "retained", "slots"))):
            raise _journal_blocked()
        names = set(os.listdir(fds["slots"]))
        frames = sorted(name for name in names if re.fullmatch(r"state-[0-9]{8}\.json", name))
        if (names - set(frames) - {"event", "finding", "directory", "capability", "manifest.json", "active.json"}
                or frames != [f"state-{number:08d}.json" for number in range(1, len(frames) + 1)]
                or ("active.json" in names) != retired):
            raise _journal_blocked()
        records = {"active.json": initial} if retired else {}
        previous, sequence = initial[1], 0
        for sequence, name in enumerate(frames, 1):
            frame_raw, pin = _read_owned_record(fds["slots"], name)
            frame = _decode_frame(frame_raw, sequence=sequence, previous=previous, before=document)
            document = frame["operation"]
            records[name] = pin
            previous = pin[1]
        if "manifest.json" in names:
            if document["state"] not in {"COMMITTED", "ABORTED"}:
                raise _journal_blocked()
            manifest_raw, pin = _read_owned_record(fds["slots"], "manifest.json")
            manifest = _decode_journal_json(manifest_raw)
            _validate_manifest(manifest)
            if manifest != document:
                raise _journal_blocked()
            records["manifest.json"] = pin
        side = _inspect_owned_layout(root, document, initial=initial, records=records)
        return {"operation_path": str(operation_path), "initial": initial, "document": document,
                "records": records, "sequence": sequence, "previous": previous, "side": side}
    finally:
        _close_preparation(fds, None)


def _layout_observation(value):
    return (type(value) is tuple and len(value) == 2
            and _journal_identity(value[0]) and _journal_hex(value[1], 64))


def _layout_record_pins(document, records):
    if type(records) is not dict or any(type(name) is not str for name in records):
        raise _journal_blocked()
    terminal = document["state"] in {"COMMITTED", "ABORTED"}
    frames = sorted(name for name in records if re.fullmatch(r"state-[0-9]{8}\.json", name))
    if (frames != [f"state-{index:08d}.json" for index in range(1, len(frames) + 1)]
            or set(records) - set(frames) - ({"manifest.json", "active.json"} if terminal else set())
            or ("active.json" in records and "manifest.json" not in records)
            or any(not _layout_observation(value) for value in records.values())):
        raise _journal_blocked()


def _check_layout_bindings(root, document, fds, bindings):
    from .publication_journal import child_identity

    named = fs.open_directory(root)
    try:
        if list(_fd_identity(named)) != document["root"]:
            raise _journal_blocked()
    except BaseException as error:
        try:
            os.close(named)
        except OSError:
            error.add_note("PUBLICATION_OWNED_DIRECTORY_CLOSE_FAILED")
        raise
    else:
        os.close(named)
    for key, parent, name, expected in bindings:
        if list(_fd_identity(fds[key])) != expected or child_identity(fds[parent], name) != expected:
            raise _journal_blocked()


def _observe_layout_members(document, fds, *, canonical_directory):
    from .publication_journal import observe_member

    members = document["members"]
    event_name = Path(members[0]["path"]).name
    observations = {
        "event": (observe_member(fds["directory"], event_name) if canonical_directory else None,
                  observe_member(fds["slots"], "event")),
        "finding": (observe_member(fds["findings"], Path(members[1]["path"]).name),
                    observe_member(fds["slots"], "finding")),
    }
    side = None
    for role, member in _journal_objects(document):
        if role == "directory":
            actual = {"canonical": member["candidate"] if canonical_directory else None,
                      "private": None if canonical_directory else member["candidate"]}
        else:
            values = observations[role]
            actual = {key: None if value is None else value[0]
                      for key, value in zip(("canonical", "private"), values, strict=True)}
            for value in values:
                if value is None:
                    continue
                if value[0] == member["candidate"]:
                    digest = member["after"]
                elif role == "finding" and value[0] == member["original"]:
                    digest = member["before"]
                else:
                    raise _journal_blocked()
                if value[1] != digest:
                    raise _journal_blocked()
        intent = document["intent"]
        if intent is not None and role == intent["member"]:
            if actual == intent["before"]:
                side = "before"
            elif actual == intent["after"]:
                side = "after"
            else:
                raise _journal_blocked()
        else:
            before, after = _intent_positions(document, role, "forward")
            if actual != (after if member["progress"] == "APPLIED" else before):
                raise _journal_blocked()
    if document["directory"]["mode"] == "create":
        expected = {event_name} if observations["event"][0] is not None else set()
        if set(os.listdir(fds["directory"])) != expected:
            raise _journal_blocked()
    private_names = {"capability", "finding"}
    if observations["event"][1] is not None:
        private_names.add("event")
    if document["directory"]["mode"] == "create" and not canonical_directory:
        private_names.add("directory")
    return side, private_names, observations


def _inspect_owned_layout(root, document, *, initial, records=None, pending=None):
    """Read/check physical facts under caller's lock; never settle or move them.

    Caller must authenticate the initial raw pin, frame/terminal record pins and
    replayed document before this call. This is NOT a journal loader or authority
    check. Intent return is 'before'/'after', preserving its recorded direction.
    """
    from .publication_journal import (
        child_identity,
        observe_member,
        open_child_directory,
    )
    from .transaction_recovery import require_publication_lock

    root = Path(root).absolute()
    require_publication_lock(root)
    _validate_manifest(document)
    document = copy.deepcopy(document)
    initial = copy.deepcopy(initial)
    records = {} if records is None else copy.deepcopy(records)
    pending = {} if pending is None else copy.deepcopy(pending)
    if (type(pending) is not dict or len(pending) > 1
            or any(type(name) is not str or re.fullmatch(r"\.record-[0-9a-f]{32}\.tmp", name) is None
                   or not _layout_observation(pin) for name, pin in pending.items())):
        raise _journal_blocked()
    if not _layout_observation(initial) or str(root) != document["root_path"]:
        raise _journal_blocked()
    _layout_record_pins(document, records)
    if "active.json" in records and records["active.json"] != initial:
        raise _journal_blocked()
    pinned = [initial, *(value for name, value in records.items() if name != "active.json"), *pending.values()]
    directory = document["directory"]
    objects = [document["root"], *document["storage"].values(), document["parents"]["findings"],
               directory["candidate"] if directory["mode"] == "create" else directory["before"],
               document["members"][0]["candidate"], document["members"][1]["candidate"],
               document["members"][1]["original"]]
    object_ids = {tuple(value) for value in objects}
    if (any(value[0][0] != document["root"][0] or tuple(value[0]) in object_ids for value in pinned)
            or len({tuple(value[0]) for value in pinned}) != len(pinned)):
        raise _journal_blocked()
    fds, bindings = {}, []
    try:
        fds["root"] = fs.open_directory(root)
        if list(_fd_identity(fds["root"])) != document["root"]:
            raise _journal_blocked()
        for key, parent, name, expected in [
            ("active", "root", ".transactions", document["storage"]["active"]),
            ("retained", "root", ".publication-retained", document["storage"]["retained"]),
            ("slots", "retained", document["id"], document["storage"]["slots"]),
            ("capability", "slots", "capability", document["storage"]["capability"]),
            ("file_capability", "capability", "files", document["storage"]["file_capability"]),
            ("directory_capability", "capability", "directories", document["storage"]["directory_capability"]),
            ("findings", "root", "findings", document["parents"]["findings"]),
        ]:
            fds[key] = open_child_directory(fds[parent], name)
            bindings.append((key, parent, name, expected))
            if list(_fd_identity(fds[key])) != expected:
                raise _journal_blocked()
        directory = document["directory"]
        canonical = child_identity(fds["root"], "proof-maintenance")
        private = child_identity(fds["slots"], "directory")
        if directory["mode"] == "existing":
            if canonical != directory["before"] or private is not None:
                raise _journal_blocked()
            canonical_directory = True
            parent, name, expected = "root", "proof-maintenance", directory["before"]
        else:
            expected = directory["candidate"]
            if canonical == expected and private is None:
                canonical_directory = True
                parent, name = "root", "proof-maintenance"
            elif private == expected and canonical is None:
                canonical_directory = False
                parent, name = "slots", "directory"
            else:
                raise _journal_blocked()
        fds["directory"] = open_child_directory(fds[parent], name)
        bindings.append(("directory", parent, name, expected))
        previous = None
        for _ in range(2):
            _check_layout_bindings(root, document, fds, bindings)
            if (child_identity(fds["root"], "proof-maintenance") != canonical
                    or child_identity(fds["slots"], "directory") != private):
                raise _journal_blocked()
            observed = _observe_layout_members(document, fds, canonical_directory=canonical_directory)
            side, private_names, _members = observed
            if (set(os.listdir(fds["slots"])) != private_names | set(records) | set(pending)
                    or set(os.listdir(fds["capability"])) != {"files", "directories"}):
                raise _journal_blocked()
            retired = "active.json" in records
            if set(os.listdir(fds["active"])) != (set() if retired else {document["id"] + ".json"}):
                raise _journal_blocked()
            active_parent, active_name = (("slots", "active.json") if retired
                                          else ("active", document["id"] + ".json"))
            if observe_member(fds[active_parent], active_name) != initial:
                raise _journal_blocked()
            if any(observe_member(fds["slots"], name) != value for name, value in (*records.items(), *pending.items())):
                raise _journal_blocked()
            if previous is not None and observed != previous:
                raise _journal_blocked()
            previous = observed
        _check_layout_bindings(root, document, fds, bindings)
        return side
    finally:
        _close_preparation(fds, None)


def _journal_blocked() -> OSError:
    return OSError("TRANSACTION_RECOVERY_BLOCKED: invalid owned-directory journal; objects retained")


def _journal_keys(value, keys):
    return type(value) is dict and all(type(key) is str for key in value) and set(value) == keys


def _journal_identity(value):
    return (type(value) is list and len(value) == 2
            and all(type(part) is int for part in value) and value[0] >= 0 and value[1] > 0)


def _journal_hex(value, length):
    return type(value) is str and re.fullmatch(r"[0-9a-f]{" + str(length) + "}", value) is not None


def _journal_objects(document):
    objects = list(zip(("event", "finding"), document["members"], strict=True))
    if document["directory"]["mode"] == "create":
        objects.insert(0, ("directory", document["directory"]))
    return objects


def _intent_positions(document, role, direction):
    member = dict(_journal_objects(document))[role]
    original = member["original"] if role == "finding" else None
    before = {"canonical": original, "private": member["candidate"]}
    after = {"canonical": member["candidate"], "private": original}
    return (before, after) if direction == "forward" else (after, before)


def _validate_manifest(document: dict) -> None:
    """Validate only the closed fixed-purpose v4 model, not physical ownership."""
    if (not _journal_keys(document, {"version", "kind", "purpose", "id", "maintenance_operation_id",
                                    "root", "root_path", "storage", "parents", "directory", "members",
                                    "state", "intent"})
            or type(document["version"]) is not int or document["version"] != 4
            or type(document["kind"]) is not str or document["kind"] != "publication_owned_directory"
            or type(document["purpose"]) is not str or document["purpose"] != "finding_proof_maintenance"
            or not _journal_hex(document["id"], 32) or not _journal_hex(document["maintenance_operation_id"], 32)
            or not _journal_identity(document["root"])):
        raise _journal_blocked()
    root_path = document["root_path"]
    if (type(root_path) is not str or "\x00" in root_path or not Path(root_path).is_absolute()
            or Path(root_path).name != ".harness" or ".." in Path(root_path).parts
            or str(Path(root_path)) != root_path):
        raise _journal_blocked()
    storage = document["storage"]
    if (not _journal_keys(storage, {"active", "retained", "slots", "capability",
                                   "file_capability", "directory_capability"})
            or not all(_journal_identity(value) for value in storage.values())
            or not _journal_keys(document["parents"], {"findings"})
            or not _journal_identity(document["parents"]["findings"])):
        raise _journal_blocked()
    directory = document["directory"]
    if type(directory) is not dict or type(directory.get("mode")) is not str:
        raise _journal_blocked()
    if directory["mode"] == "create":
        if (not _journal_keys(directory, {"path", "mode", "before", "candidate", "slot", "progress"})
                or directory["before"] is not None or not _journal_identity(directory["candidate"])
                or directory["slot"] != "directory"):
            raise _journal_blocked()
        directory_identity = directory["candidate"]
    elif directory["mode"] == "existing":
        if (not _journal_keys(directory, {"path", "mode", "before"})
                or not _journal_identity(directory["before"])):
            raise _journal_blocked()
        directory_identity = directory["before"]
    else:
        raise _journal_blocked()
    if directory["path"] != "proof-maintenance":
        raise _journal_blocked()
    members = document["members"]
    if type(members) is not list or len(members) != 2:
        raise _journal_blocked()
    for index, member in enumerate(members):
        if (not _journal_keys(member, {"path", "parent", "slot", "before", "after",
                                      "original", "candidate", "progress"})
                or not _journal_hex(member["after"], 64) or not _journal_identity(member["candidate"])):
            raise _journal_blocked()
        if index == 0:
            if (member["path"] != f'proof-maintenance/{document["maintenance_operation_id"]}.json'
                    or member["parent"] != "directory" or member["slot"] != "event"
                    or member["before"] is not None or member["original"] is not None):
                raise _journal_blocked()
        else:
            path = member["path"]
            if (type(path) is not str or not path.startswith("findings/") or not path.endswith(".yaml")
                    or any(char in path[9:] for char in ("/", "\\", "\x00"))
                    or member["parent"] != "findings" or member["slot"] != "finding"
                    or not _journal_hex(member["before"], 64) or not _journal_identity(member["original"])):
                raise _journal_blocked()
    identities = [document["root"], *storage.values(), document["parents"]["findings"], directory_identity,
                  members[0]["candidate"], members[1]["candidate"], members[1]["original"]]
    if (any(value[0] != document["root"][0] for value in identities)
            or len({tuple(value) for value in identities}) != len(identities)):
        raise _journal_blocked()
    state = document["state"]
    if type(state) is not str or state not in {"PREPARED", "APPLYING", "VALIDATING", "ABORTING", "COMMITTED", "ABORTED"}:
        raise _journal_blocked()
    objects = _journal_objects(document)
    progress = [member["progress"] for _, member in objects]
    if any(type(value) is not str or value not in {"PREPARED", "APPLIED", "RESTORED"} for value in progress):
        raise _journal_blocked()
    ranks = [{"APPLIED": 0, "RESTORED": 1, "PREPARED": 2}[value] for value in progress]
    if (ranks != sorted(ranks) or (state == "PREPARED" and any(value != "PREPARED" for value in progress))
            or (state in {"APPLYING", "VALIDATING", "COMMITTED"} and "RESTORED" in progress)
            or (state in {"VALIDATING", "COMMITTED"} and any(value != "APPLIED" for value in progress))
            or (state == "ABORTED" and "APPLIED" in progress)):
        raise _journal_blocked()
    intent = document["intent"]
    if intent is not None:
        if (not _journal_keys(intent, {"member", "direction", "before", "after"})
                or type(intent["member"]) is not str or intent["member"] not in dict(objects)
                or type(intent["direction"]) is not str or intent["direction"] not in {"forward", "abort"}
                or state != {"forward": "APPLYING", "abort": "ABORTING"}[intent["direction"]]):
            raise _journal_blocked()
        direction = intent["direction"]
        expected_progress = "PREPARED" if direction == "forward" else "APPLIED"
        eligible = [role for role, member in objects if member["progress"] == expected_progress]
        if not eligible or intent["member"] != (eligible[0] if direction == "forward" else eligible[-1]):
            raise _journal_blocked()
        for value, expected in zip((intent["before"], intent["after"]),
                                   _intent_positions(document, intent["member"], direction), strict=True):
            if (not _journal_keys(value, {"canonical", "private"})
                    or any(part is not None and not _journal_identity(part) for part in value.values())
                    or value != expected):
                raise _journal_blocked()


def _unique_journal_pairs(pairs):
    value = dict(pairs)
    if len(value) != len(pairs):
        raise ValueError("duplicate journal key")
    return value


def _decode_journal_json(raw):
    if type(raw) is not bytes:
        raise _journal_blocked()
    try:
        document = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_journal_pairs)
        encoded = json.dumps(document, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
        if raw != encoded:
            raise _journal_blocked()
        return document
    except (ValueError, RecursionError) as error:
        raise _journal_blocked() from error


def _decode_initial_manifest(raw: bytes) -> dict:
    """Decode a PREPARED base; no filesystem or authorization facts are inferred."""
    document = _decode_journal_json(raw)
    _validate_manifest(document)
    if document["state"] != "PREPARED":
        raise _journal_blocked()
    return document


def _immutable_manifest(document):
    value = copy.deepcopy(document)
    value.pop("state")
    value.pop("intent")
    for _, member in _journal_objects(value):
        member.pop("progress")
    return value


def _transition_manifest(before, after):
    """Replay legal metadata edges; filesystem position checks remain mandatory."""
    _validate_manifest(before)
    _validate_manifest(after)
    if _immutable_manifest(before) != _immutable_manifest(after):
        raise _journal_blocked()
    old_state, state = before["state"], after["state"]
    old_intent, intent = before["intent"], after["intent"]
    old_progress = [member["progress"] for _, member in _journal_objects(before)]
    progress = [member["progress"] for _, member in _journal_objects(after)]
    if old_state != state:
        edges = {("PREPARED", "APPLYING"), ("PREPARED", "ABORTING"), ("APPLYING", "VALIDATING"),
                 ("APPLYING", "ABORTING"), ("VALIDATING", "COMMITTED"), ("VALIDATING", "ABORTING"),
                 ("ABORTING", "ABORTED")}
        if ((old_state, state) not in edges or old_intent is not None or intent is not None
                or old_progress != progress):
            raise _journal_blocked()
        return
    if state not in {"APPLYING", "ABORTING"}:
        raise _journal_blocked()
    if old_intent is None and intent is not None and progress == old_progress:
        return  # Shape validation also checked direction, next eligible member and positions.
    if old_intent is not None and intent is None:
        settled = copy.deepcopy(before)
        settled["intent"] = None
        if after == settled:
            return  # Producer must verify actual unchanged positions before clearing an intent.
        member = dict(_journal_objects(settled))[old_intent["member"]]
        member["progress"] = "APPLIED" if old_intent["direction"] == "forward" else "RESTORED"
        if after == settled:
            return
    raise _journal_blocked()


def _decode_frame(raw: bytes, *, sequence: int, previous: str, before: dict) -> dict:
    """Replay one step using the caller-pinned prior digest/document, without IO."""
    if type(sequence) is not int or sequence <= 0 or not _journal_hex(previous, 64):
        raise _journal_blocked()
    frame = _decode_journal_json(raw)
    if (not _journal_keys(frame, {"version", "sequence", "previous", "operation"})
            or type(frame["version"]) is not int or frame["version"] != 4
            or type(frame["sequence"]) is not int or frame["sequence"] != sequence
            or frame["previous"] != previous):
        raise _journal_blocked()
    _transition_manifest(before, frame["operation"])
    return frame
