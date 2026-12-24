"""Operation records and the request IDs that name them.

The extension names an operation ``op_<request_id>``. A request ID is unique
among live operations: one that matches a live operation's is refused with
``InvalidRequest`` before any effect, and one that reuses an ended operation's
gets a fresh record under that name, never the ended operation's.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from gwz.protocol.codec import decode_message, encode_message
from gwz.protocol.generated import (
    AggregateStatus,
    EventKind,
    InitFromSourcesRequest,
    InvocationContext,
    OperationEvent,
    OperationResult,
    RequestMeta,
    WorkspaceRef,
)
from gwz.client_helpers import sources

from native_helpers import native_module

_METHOD = ("init_from_sources", "InitFromSourcesRequest", "InitFromSourcesResponse")


def init_request(base: Path, request_id: str, name: str) -> bytes:
    """A request that fails resolving its source, whose failure names it."""
    request = InitFromSourcesRequest(
        meta=RequestMeta(
            request_id=request_id,
            schema_version="gwz.protocol/v0",
            workspace=WorkspaceRef(root=str(base), workspace_id=None),
            selection=None,
            policy=None,
            dry_run=None,
            attribution=None,
            transport=None,
            invocation=InvocationContext(caller_cwd=str(base)),
        ),
        workspace_root=str(base / "workspace"),
        sources=sources([f"file://{base / f'{name}-source'}"]),
        target=None,
        workspace_id=None,
    )
    return encode_message("InitFromSourcesRequest", request)


def submit(native, payload: bytes) -> str:
    accepted = decode_message(
        "InitFromSourcesResponse", bytes(native.submit(*_METHOD, payload))
    )
    return accepted.response.meta.operation_id


def result(native, operation_id: str) -> OperationResult:
    return decode_message("OperationResult", bytes(native.operation_result(operation_id)))


def failure(native, operation_id: str) -> str:
    outcome = result(native, operation_id)
    assert outcome.aggregate_status is AggregateStatus.failed
    return " ".join(error.message for error in outcome.errors)


def events(native, operation_id: str) -> list[OperationEvent]:
    return [
        decode_message("OperationEvent", bytes(payload))
        for payload in native.subscribe_events(operation_id)
    ]


def test_a_request_id_reused_after_its_operation_ended_gets_a_fresh_record(
    tmp_path: Path,
) -> None:
    native = native_module()
    first = submit(native, init_request(tmp_path, "req_reused", "first"))
    assert "first-source" in failure(native, first)
    first_events = [event.kind for event in events(native, first)]

    second = submit(native, init_request(tmp_path, "req_reused", "second"))
    assert second == first, "the operation ID follows the request ID"
    outcome = failure(native, second)
    assert "second-source" in outcome, "the second operation's outcome, not the first's"
    assert "first-source" not in outcome
    assert [event.kind for event in events(native, second)] == first_events


def test_a_request_id_that_matches_a_live_operation_is_refused_before_any_effect(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    native = native_module()
    monkeypatch.setenv("GWZ_PY_TEST_EVENT_DELAY_MS", "3000")
    running = submit(native, init_request(tmp_path, "req_live", "running"))
    duplicate = tmp_path / "duplicate"
    duplicate.mkdir()
    payload = init_request(duplicate, "req_live", "duplicate")
    for entry in (native.submit, native.call):
        with pytest.raises(RuntimeError) as refused:
            entry(*_METHOD, payload)
        assert getattr(refused.value, "code", None) == "InvalidRequest", refused.value
        assert "op_req_live" in str(refused.value)
    assert list(duplicate.iterdir()) == [], "the refused requests had no effect"

    outcome = failure(native, running)
    assert "running-source" in outcome and "duplicate-source" not in outcome
    kinds = [event.kind for event in events(native, running)]
    assert kinds.count(EventKind.operation_started) == 1
    assert kinds.count(EventKind.operation_finished) == 1


def test_a_failed_call_ends_its_record_so_its_request_id_can_run_again(
    tmp_path: Path,
) -> None:
    native = native_module()
    with pytest.raises(RuntimeError) as failed:
        native.call(*_METHOD, init_request(tmp_path, "req_called", "called"))
    assert getattr(failed.value, "code", None) == "GitCommandFailed"
    with pytest.raises(RuntimeError) as recorded:
        native.try_operation_result("op_req_called")
    assert getattr(recorded.value, "code", None) == "GitCommandFailed"
    assert "called-source" in str(recorded.value)
    again = submit(native, init_request(tmp_path, "req_called", "again"))
    assert "again-source" in failure(native, again)
