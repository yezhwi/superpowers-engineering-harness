"""Durable one-member v3 lifecycle publication under the existing owner lock."""

from contextlib import contextmanager, suppress

from . import publication_journal, source_access
from .plan_surface_append import _load, _require, _source
from .plan_surface_publication import _encode, validate_published_append
from .transaction import _report_publication_failure


def capture_lifecycle_sources(root, task, plan, execution):
    """Pin actual live inputs before deriving lifecycle policy/proof."""
    sources = {name: _source(root, name) for name in ("current-task.yaml", "plan.yaml", "plan-execution.yaml")}
    _require(all(_load(sources[name].content) == value for name, value in (
        ("current-task.yaml", task), ("plan.yaml", plan), ("plan-execution.yaml", execution))),
        "PLAN_APPEND_SOURCE_CHANGED")
    identity = source_access.node_identity_beneath(root, root, node_kind="directory")["identity"]
    return sources, identity


@contextmanager
def _reported_operation(root, member):
    operation = None
    try:
        with publication_journal.prepare(root, (member,)) as operation:
            yield operation
    except BaseException:
        if operation is not None:
            _report_publication_failure(operation.document, "plan-execution.yaml")
        raise


def publish_lifecycle(root, candidate, captured):
    """Retain old log inode; unknown inputs block, committed errors never undo."""
    sources, identity = captured
    payload = _encode(candidate)
    _require(len(payload) <= 4 * 1024 * 1024, "PLAN_APPEND_SOURCE_INVALID")

    def unchanged(*, published=False):
        _require(source_access.node_identity_beneath(root, root, node_kind="directory")["identity"] == identity,
                 "PLAN_APPEND_SOURCE_CHANGED")
        for name, original in sources.items():
            if published and name == "plan-execution.yaml":
                continue
            _require(_source(root, name) == original, "PLAN_APPEND_SOURCE_CHANGED")

    unchanged()
    member = publication_journal.Member("plan-execution.yaml", sources["plan-execution.yaml"].content, payload)
    with _reported_operation(root, member) as operation:
        try:
            _require(operation.document["root"] == identity and operation.document["members"][0]["original"]
                     == [sources["plan-execution.yaml"].device, sources["plan-execution.yaml"].inode],
                     "PLAN_APPEND_SOURCE_CHANGED")
            unchanged()
            operation.apply()
            unchanged(published=True)
            actual = _source(root, "plan-execution.yaml")
            _require(actual.content == payload and [actual.device, actual.inode]
                     == operation.document["members"][0]["candidate"], "PLAN_APPEND_SOURCE_CHANGED")
            validated = validate_published_append(root)
            _require(validated["execution"] == candidate, "PLAN_APPEND_SOURCE_CHANGED")
            unchanged(published=True)
            operation.commit()
        except BaseException:
            if operation.document["state"] not in {"COMMITTED", "ABORTED"}:
                with suppress(BaseException):
                    operation.abort()
            raise
