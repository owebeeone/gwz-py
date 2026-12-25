from __future__ import annotations

import dataclasses
from enum import Enum
from pathlib import Path
from typing import Any

from .common import enum_label


def json_default(value: Any) -> Any:
    if dataclasses.is_dataclass(value):
        return dataclasses.asdict(value)
    if isinstance(value, Enum):
        return value.name
    if isinstance(value, Path):
        return str(value)
    raise TypeError(f"{type(value).__name__} is not JSON serializable")


def operation_event_json(event: Any) -> dict[str, Any]:
    """Render the shared JSONL event shape used by the Rust CLI."""
    return {
        "kind": "event",
        "operation_id": event.operation_id,
        "request_id": event.request_id,
        "sequence": event.sequence,
        "timestamp_ms": event.timestamp_ms,
        "event_kind": enum_label(event.kind),
        "severity": enum_label(event.severity),
        "member_id": event.member_id,
        "member_path": event.member_path,
        "message": event.message,
        "member": protocol_json(event.member),
        "error": protocol_json(event.error),
        "attribution": protocol_json(event.attribution),
        "progress": protocol_json(event.progress),
        "target_kind": (
            enum_label(event.target_kind) if event.target_kind is not None else None
        ),
        "merge_state": (
            enum_label(event.merge_state) if event.merge_state is not None else None
        ),
        "merge_member": (
            merge_repo_json(event.merge_member)
            if event.merge_member is not None
            else None
        ),
        "artifact_path": event.artifact_path,
    }


def protocol_json(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, Enum):
        return enum_label(value)
    if dataclasses.is_dataclass(value):
        return {
            field.name: protocol_json(getattr(value, field.name))
            for field in dataclasses.fields(value)
        }
    if isinstance(value, (list, tuple)):
        return [protocol_json(item) for item in value]
    if isinstance(value, dict):
        return {key: protocol_json(item) for key, item in value.items()}
    if isinstance(value, Path):
        return str(value)
    return value


def merge_response_json(response: Any) -> dict[str, Any]:
    envelope, counts = response.response, response.participant_counts
    meta = envelope.meta
    merge = {
        "merge_id": response.merge_id,
        "state": enum_label(response.state),
        "open": response.open,
        "participant_counts": json_fields(
            counts,
            "total",
            "planned",
            "up_to_date",
            "fast_forwarded",
            "merged",
            "conflicted",
            "failed",
            "unattempted",
            "continued",
            "aborted",
            "rolled_back",
        ),
        "repos": [merge_repo_json(repo) for repo in response.repos],
        "operation_drift": [
            {"kind": enum_label(drift.kind), "message": drift.message}
            for drift in response.operation_drift
        ],
        "preservation": (
            [merge_preservation_json(entry) for entry in response.preservation]
            if response.preservation is not None
            else None
        ),
        "publication_step": (
            enum_label(response.publication_step)
            if response.publication_step is not None
            else None
        ),
        "record": protocol_json(response.record),
    }
    # DR-1: the machine truth about crash recovery, at parity with the Rust
    # CLI. An op that decided nothing (abort, status, gc) omits the key rather
    # than rendering a null one, which keeps every pre-DR-1 payload -- the
    # cli_parity fixture included -- byte-identical.
    crash_recovery = getattr(response, "crash_recovery", None)
    if crash_recovery is not None:
        merge["crash_recovery"] = merge_crash_recovery_json(crash_recovery)
    return {
        "kind": "response",
        "meta": {
            **json_fields(meta, "request_id", "schema_version"),
            "action": enum_label(meta.action),
            "aggregate_status": enum_label(meta.aggregate_status),
            **json_fields(meta, "operation_id", "message"),
        },
        "members": [json_default(member) for member in envelope.members],
        "errors": [merge_error_json(error) for error in envelope.errors],
        "workspace_git_status": None,
        "branch_repos": None,
        "merge": merge,
        "stash_bundles": None,
    }


def merge_crash_recovery_json(value: Any) -> dict[str, Any]:
    # M5d: `handles_ok` rides the same object, rendered exactly as its two
    # optional siblings are -- present as a key, `null` when gwz-core left it
    # absent (which it does above the bar). The Rust CLI's
    # `merge_crash_recovery_json` renders the same three optional keys the same
    # way, and the cross-driver parity test compares the two payloads.
    return {
        "supported": value.supported,
        "filesystem": value.filesystem,
        "gap": enum_label(value.gap) if value.gap is not None else None,
        "handles_ok": value.handles_ok,
    }


def merge_repo_json(repo: Any) -> dict[str, Any]:
    value = json_fields(
        repo,
        "target_id",
        "path",
        "source_ref",
        "source_commit",
        "target_branch",
        "before_commit",
        "resulting_commit",
        "live_commit",
        "prediction_complete",
        "conflict_paths",
        "continue_eligible",
        "abort_eligible",
    )
    value.update(
        target_kind=enum_label(repo.target_kind),
        state=enum_label(repo.state),
        predicted=enum_label(repo.predicted) if repo.predicted else None,
        drift=[merge_participant_drift_json(drift) for drift in repo.drift],
        error=merge_error_json(repo.error) if repo.error else None,
        pending_action=(
            {
                "kind": enum_label(repo.pending_action.kind),
                "state": enum_label(repo.pending_action.state),
                "message": repo.pending_action.message,
            }
            if repo.pending_action is not None
            else None
        ),
    )
    return value


def merge_participant_drift_json(drift: Any) -> dict[str, Any]:
    value = json_fields(
        drift,
        "message",
        "expected_branch",
        "live_branch",
        "expected_head",
        "live_head",
        "expected_merge_head",
        "live_merge_head",
    )
    return {"kind": enum_label(drift.kind), **value}


def merge_preservation_json(entry: Any) -> dict[str, Any]:
    return json_fields(
        entry,
        "target_id",
        "path",
        "backup_ref",
        "backup_commit",
        "stash_id",
        "stash_object_id",
    )


def merge_error_json(error: Any) -> dict[str, Any]:
    return {
        **json_fields(error, "message", "member_id", "member_path", "detail"),
        "code": enum_label(error.code),
        "target_kind": (
            enum_label(error.target_kind) if error.target_kind is not None else None
        ),
        "record_context": record_context_json(
            getattr(error, "record_context", None)
        ),
    }


def record_context_json(context: Any) -> dict[str, Any] | None:
    if context is None:
        return None
    value = context if isinstance(context, dict) else vars_from_fields(context)
    required_wave = value.get("required_wave")
    return {
        "merge_id": value.get("merge_id"),
        "schema": value.get("schema"),
        "record_schema_version": value.get("record_schema_version"),
        "required_wave": (
            enum_label(required_wave) if required_wave is not None else None
        ),
        "legacy_mode": value.get("legacy_mode"),
    }


def vars_from_fields(value: Any) -> dict[str, Any]:
    return {
        name: getattr(value, name)
        for name in (
            "merge_id",
            "schema",
            "record_schema_version",
            "required_wave",
            "legacy_mode",
        )
    }


def json_fields(value: Any, *names: str) -> dict[str, Any]:
    return {name: getattr(value, name) for name in names}


def drop_connections(meta: Any) -> None:
    """Leave out what only --verbose shows in the output for machines."""
    for row in getattr(meta, "transport", None) or []:
        row.connection = None


def transport_human_lines(rows: Any) -> list[str]:
    """One line for each remote of a repository, whatever the number of calls."""
    remotes: dict[tuple[str, str], list[Any]] = {}
    for row in rows:
        remotes.setdefault((row.repository_path, row.remote), []).append(row)
    lines = (_remote_human_line(calls) for calls in remotes.values())
    return [line for line in lines if line is not None]


def _remote_human_line(calls: list[Any]) -> str | None:
    # The last that signed in, or tried to.
    row = next((row for row in reversed(calls) if row.credential_offered), calls[-1])
    connections = [row.connection for row in calls if row.connection is not None]
    method = row.credential_method.name
    if method == "unknown" and not row.credential_offered and not connections:
        return None
    authenticated = "unknown" if row.authenticated is None else "yes" if row.authenticated else "no"
    line = (
        f"{row.repository_path} {row.remote}: credential={method} "
        f"source={row.selection_source.name} offered={str(row.credential_offered).lower()} "
        f"authenticated={authenticated}"
    )
    if row.public_key_fingerprint is not None:
        line += f" fingerprint={row.public_key_fingerprint}"
    if connections:
        reused = sum(connection.reused for connection in connections)
        line += (
            f" calls={len(connections)} opened={len(connections) - reused} reused={reused}"
            f" attempts={sum(connection.attempts for connection in connections)}"
        )
        for name in ("waiting", "connecting", "signing_in", "transferring"):
            line += f" {name}={sum(getattr(it, f'{name}_ms') for it in connections)}ms"
    return line
