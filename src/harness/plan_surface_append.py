"""Read-only previews and current selected authority, never a Plan writer.

No staging, locks that create files, namespace enumeration, recovery, Decision
creation or acceptance. A checked preview is not a lease or Gate conclusion.
"""

import json
import re
from fnmatch import fnmatchcase
from hashlib import sha256
from pathlib import Path

import yaml
from jsonschema import ValidationError, validate

from . import decision, source_access
from .plan_execution import replay_plan_execution, semantic_plan_fingerprint
from .plan_versioning import _surface_path, _validate_plan
from .schema_resources import read_schema

_MAX_SOURCE_BYTES = 4 * 1024 * 1024


class PlanSurfaceAppendError(ValueError):
    """Payload-safe refusal of a read-only append request."""


def _require(condition, code):
    if not condition:
        raise PlanSurfaceAppendError(code) from None


class _UniqueLoader(yaml.SafeLoader):
    pass


def _mapping(loader, node):
    result = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node)
        if key in result:
            raise PlanSurfaceAppendError("PLAN_APPEND_SOURCE_INVALID")
        result[key] = loader.construct_object(value_node)
    return result


_UniqueLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _mapping)


def _load(raw):
    text = raw.decode("utf-8")
    # This new domain does not expand aliases or accept duplicate mapping keys.
    # Legacy Decision/task readers and their YAML policy are unchanged.
    _require(not any(isinstance(token, yaml.tokens.AliasToken) for token in yaml.scan(text)),
             "PLAN_APPEND_SOURCE_INVALID")
    return yaml.load(text, Loader=_UniqueLoader)


def _digest(value):
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()
    return "sha256:" + sha256(raw).hexdigest()


def _source_row(snapshot):
    return {"sha256": "sha256:" + sha256(snapshot.content).hexdigest(),
            "device": snapshot.device, "inode": snapshot.inode}


def _source(root, name):
    return source_access.read_regular_snapshot_beneath(root / name, root, max_bytes=_MAX_SOURCE_BYTES)


def _paths(root, paths, task):
    _require(isinstance(paths, (tuple, list)) and bool(paths) and all(_surface_path(path) for path in paths),
             "PLAN_SURFACE_PATH_INVALID")
    _require(len(paths) == len(set(paths)), "PLAN_SURFACE_DUPLICATE")
    protected = list(task.get("scope", {}).get("protected_user_paths", []))
    protected += (task.get("risk", {}).get("user_changes") or {}).get("paths", [])
    observations = []
    for path in paths:
        _require(path.split("/", 1)[0] not in {".git", ".harness", ".harness-store"}, "PLAN_SURFACE_PATH_INVALID")
        _require(not any(fnmatchcase(path, pattern) or path == pattern.rstrip("/")
                         or path.startswith(pattern.rstrip("/") + "/") for pattern in protected),
                 "PLAN_SURFACE_PROTECTED")
        parts = path.split("/")
        for index in range(1, len(parts) + 1):
            target = root.parent.joinpath(*parts[:index])
            kind = "file" if index == len(parts) else "directory"
            try:
                identity = source_access.node_identity_beneath(target, root.parent, node_kind=kind)
            except FileNotFoundError:
                observations.append((str(target), None))
                break
            observations.append((str(target), identity))
    return observations


def _selected_authority(record, task_id, preview, preview_sha256, decision_id):
    """Selection facts shared by current checks and immutable audit snapshots."""
    decision._validate(record)
    selected = record["selected"]
    _require(record["id"] == decision_id and record["task_id"] == task_id and record["status"] == "ACCEPTED"
             and isinstance(record["accepted_at"], str) and bool(record["accepted_at"].strip())
             and record["superseded_by"] is None and record["constraints"] == []
             and selected is not None and selected["decided_by"] == "user", "PLAN_SURFACE_AUTHORITY_REQUIRED")
    expected_source = ("accepted_recommendation" if selected["option"] == record["recommendation"]["option"]
                       else "user_override")
    _require(selected["source"] == expected_source, "PLAN_SURFACE_AUTHORITY_REQUIRED")
    option = next(option for option in record["options"] if option["id"] == selected["option"])
    _require(set(option) == {"id", "description", "plan_surface_authorization"}, "PLAN_SURFACE_AUTHORITY_REQUIRED")
    grant = option["plan_surface_authorization"]
    _require(_digest(grant["preview"]) == grant["preview_sha256"] == preview_sha256
             and grant["preview"] == preview, "PLAN_SURFACE_PREVIEW_MISMATCH")
    return selected["option"]


def _authority(read, task_id, preview, preview_sha256, decision_id):
    _require(isinstance(decision_id, str) and re.fullmatch(r"DEC-[0-9]+", decision_id) is not None,
             "PLAN_SURFACE_AUTHORITY_REQUIRED")
    snapshot, record = read("decisions/" + decision_id + ".yaml")
    option_id = _selected_authority(record, task_id, preview, preview_sha256, decision_id)
    _, index = read("decisions/index.yaml")
    _require(isinstance(index, dict) and set(index) == {"decisions"} and isinstance(index["decisions"], list),
             "PLAN_SURFACE_AUTHORITY_REQUIRED")
    keys = {"id", "task_id", "status", "supersedes", "superseded_by", "sha256"}
    _require(all(isinstance(row, dict) and set(row) == keys and isinstance(row["id"], str)
                 for row in index["decisions"]), "PLAN_SURFACE_AUTHORITY_REQUIRED")
    ids = [row["id"] for row in index["decisions"]]
    _require(len(ids) == len(set(ids)), "PLAN_SURFACE_AUTHORITY_REQUIRED")
    metadata = next(row for row in index["decisions"] if row["id"] == decision_id)
    actual_hash = _source_row(snapshot)["sha256"]
    _require(metadata == {**{key: record[key] for key in keys - {"sha256"}}, "sha256": actual_hash},
             "PLAN_SURFACE_AUTHORITY_REQUIRED")
    return {"decision_id": decision_id, "option": option_id, "sha256": actual_hash}


def preview_surface_append(root: Path, item_id: str, surfaces: tuple[str, ...], *, reason: str,
                           decision_id: str | None = None) -> dict:
    """Return a source-bound preview; optional Decision check never publishes."""
    try:
        root = Path(root).absolute()
        identity = source_access.node_identity_beneath(root, root, node_kind="directory")
        sources = {}

        def read(name):
            current = _source(root, name)
            _require(name not in sources or sources[name] == current, "PLAN_APPEND_SOURCE_CHANGED")
            sources[name] = current
            return current, _load(current.content)

        task_source, task = read("current-task.yaml")
        validate(task, read_schema("task.schema.json"))
        _require(task["state"] == "IMPLEMENTING" and task.get("plan_reconciliation", {}).get("enabled") is True
                 and task["plan_reconciliation"].get("mode") == "task_and_final", "PLAN_SURFACE_STATE_INVALID")
        task_id = task["task"]["id"]
        _require(isinstance(task_id, str) and re.fullmatch(r"TASK-[0-9]+", task_id) is not None,
                 "PLAN_SURFACE_STATE_INVALID")
        _require(isinstance(reason, str) and bool(reason.strip()), "PLAN_SURFACE_REASON_REQUIRED")
        plan_source, plan = read("plan.yaml")
        _validate_plan(plan)
        execution_source, execution = read("plan-execution.yaml")
        _require(type(execution.get("version")) is int and execution["version"] in {2, 3},
                 "PLAN_SURFACE_VERSION_UNSUPPORTED")
        validate(execution, read_schema("plan-execution.schema.json"))
        if execution["version"] == 3:
            from .plan_surface_publication import validate_published_append

            published = validate_published_append(root)
            _require(published["plan"] == plan and published["execution"] == execution,
                     "PLAN_APPEND_SOURCE_CHANGED")
        replay = replay_plan_execution(plan, execution)
        _require(not replay.issues, "PLAN_SURFACE_HISTORY_INVALID")
        _require(replay.active_item == item_id and replay.items.get(item_id, {}).get("status") == "IN_PROGRESS",
                 "PLAN_SURFACE_ACTIVE_ITEM_REQUIRED")
        observations = _paths(root, surfaces, task)
        current = next(item for item in plan["items"] if item["id"] == item_id)
        _require(not set(surfaces).intersection(current.get("surfaces", [])), "PLAN_SURFACE_ALREADY_DECLARED")
        preview = {"version": 1, "task_id": task_id, "item_id": item_id,
                   "harness_identity": identity["identity"], "task_source": _source_row(task_source),
                   "plan_source": _source_row(plan_source), "execution_source": _source_row(execution_source),
                   "plan_fingerprint": semantic_plan_fingerprint(plan), "execution_version": execution["version"],
                   "sequence": execution["sequence"], "append_surfaces": sorted(surfaces, key=lambda path: path.encode("utf-8")),
                   "reason": reason}
        schema = read_schema("decision.schema.json")
        validate(preview, {"$schema": schema["$schema"], "$ref": "#/definitions/planSurfacePreview",
                           "definitions": schema["definitions"]})
        digest = _digest(preview)
        authority = _authority(read, task_id, preview, digest, decision_id) if decision_id is not None else None
        for name, original in sources.items():
            _require(_source(root, name) == original, "PLAN_APPEND_SOURCE_CHANGED")
        _require(source_access.node_identity_beneath(root, root, node_kind="directory") == identity
                 and _paths(root, surfaces, task) == observations, "PLAN_APPEND_SOURCE_CHANGED")
        return {"mode": "dry_run", "preview": preview, "preview_sha256": digest, "authorization": authority}
    except PlanSurfaceAppendError:
        raise
    except source_access.ContextBuildError as exc:
        code = "PLAN_APPEND_SOURCE_CHANGED" if exc.code == "CONTEXT_STALE" else "PLAN_APPEND_SOURCE_INVALID"
        raise PlanSurfaceAppendError(code) from None
    except (OSError, ValueError, TypeError, KeyError, AttributeError, StopIteration, RecursionError,
            ValidationError, yaml.YAMLError, decision.DecisionError):
        raise PlanSurfaceAppendError("PLAN_APPEND_SOURCE_INVALID") from None
