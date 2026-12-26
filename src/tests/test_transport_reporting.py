from types import SimpleNamespace
import json
import pytest

from gwz.cli_render import render_response
from gwz.protocol.generated import (
    AggregateStatus, TransportObservation, TransportOperation,
    TransportConnection, TransportCredentialMethod, TransportSelectionSource,
)


def test_transport_output_does_not_turn_an_offer_into_authentication() -> None:
    row = TransportObservation(
        repository_path="repos/app", remote="origin", operation=TransportOperation.push,
        credential_method=TransportCredentialMethod.file,
        selection_source=TransportSelectionSource.invocation_default,
        credential_offered=True, authenticated=None, public_key_fingerprint=None, connection=None,
    )
    response = SimpleNamespace(response=SimpleNamespace(meta=SimpleNamespace(
        transport=[row], aggregate_status=AggregateStatus.ok,
    )))
    human = render_response(response)
    assert "credential=file" not in human
    human = render_response(response, show_transport=True)
    assert "credential=file source=invocation_default offered=true authenticated=unknown" in human
    row.authenticated = True
    assert "authenticated=yes" in render_response(response, show_transport=True)


def test_the_calls_to_a_remote_take_one_line_and_their_times_are_added() -> None:
    # The same as the Rust CLI's.
    def call(remote: str, reused: bool, method: TransportCredentialMethod) -> TransportObservation:
        return TransportObservation(
            repository_path="a", remote=remote, operation=TransportOperation.fetch,
            credential_method=method, selection_source=TransportSelectionSource.ambient,
            credential_offered=not reused, authenticated=None if reused else True,
            public_key_fingerprint=None,
            connection=TransportConnection(
                reused=reused, attempts=int(not reused), waiting_ms=1, connecting_ms=2,
                signing_in_ms=3, transferring_ms=4,
            ),
        )

    agent, unknown = TransportCredentialMethod.agent, TransportCredentialMethod.unknown
    rows = [call("origin", False, agent), call("other", True, unknown), call("origin", True, unknown)]
    response = SimpleNamespace(response=SimpleNamespace(meta=SimpleNamespace(
        transport=rows, aggregate_status=AggregateStatus.ok,
    )))
    assert render_response(response, show_transport=True).splitlines()[1:] == [
        "a origin: credential=agent source=ambient offered=true authenticated=yes calls=2 opened=1 "
        "reused=1 attempts=1 waiting=2ms connecting=4ms signing_in=6ms transferring=8ms",
        "a other: credential=unknown source=ambient offered=false authenticated=unknown calls=1 "
        "opened=0 reused=1 attempts=0 waiting=1ms connecting=2ms signing_in=3ms transferring=4ms",
    ]


def test_transport_rows_are_serializable_without_secret_material() -> None:
    from gwz.cli_render_parts.machine import json_default
    row = TransportObservation(
        repository_path="repos/app", remote="origin", operation=TransportOperation.fetch,
        credential_method=TransportCredentialMethod.agent,
        selection_source=TransportSelectionSource.ambient,
        credential_offered=True, authenticated=True, public_key_fingerprint=None, connection=None,
    )
    value = json.loads(json.dumps(row, default=json_default))
    assert value["credential_method"] == "agent"
    assert value["public_key_fingerprint"] is None
    assert "private_key_path" not in value


@pytest.mark.parametrize("streamed", [False, True])
def test_failed_operations_keep_transport_evidence_in_error_output(streamed: bool) -> None:
    from gwz.cli_render_parts.errors import render_error
    from gwz.client_helpers import raise_for_response
    from gwz.errors import GwzOperationError
    from gwz.protocol.generated import (
        ActionKind, OperationResult, PushResponse, ResponseEnvelope, ResponseMeta,
    )
    rows = [TransportObservation(
        repository_path="repos/app", remote="origin", operation=TransportOperation.push,
        credential_method=TransportCredentialMethod.file,
        selection_source=TransportSelectionSource.invocation_default,
        credential_offered=True, authenticated=None, public_key_fingerprint=None, connection=None,
    )]
    if streamed:
        response = OperationResult(
            operation_id="op_failure", request_id="req_failure", action=ActionKind.push,
            aggregate_status=AggregateStatus.failed, started_at_ms=1, finished_at_ms=2,
            members=[], errors=[], attribution=None, transport=rows,
        )
    else:
        response = PushResponse(response=ResponseEnvelope(
            meta=ResponseMeta(
                request_id="req_failure", schema_version="gwz.protocol/v0",
                action=ActionKind.push, aggregate_status=AggregateStatus.failed,
                operation_id="op_failure", message=None, attribution=None, transport=rows,
            ), members=[], errors=[],
        ))
    with pytest.raises(GwzOperationError) as caught:
        raise_for_response(response)
    assert "offered=true authenticated=unknown" not in render_error(caught.value)
    assert "offered=true authenticated=unknown" in render_error(
        caught.value, show_transport=True
    )
    rows[0].connection = TransportConnection(
        reused=False, attempts=1, waiting_ms=0, connecting_ms=1, signing_in_ms=2, transferring_ms=3,
    )
    verbose = json.loads(render_error(caught.value, json_mode=True, show_transport=True))
    assert verbose["meta"]["transport"][0]["connection"]["signing_in_ms"] == 2
    machine = json.loads(render_error(caught.value, json_mode=True))
    assert machine["meta"]["transport"][0]["connection"] is None
    assert machine["meta"]["operation_id"] == "op_failure"
    assert machine["meta"]["transport"][0]["authenticated"] is None
