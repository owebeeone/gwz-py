"""Stable rendering facade for the Python CLI."""

from __future__ import annotations

import json
from enum import Enum
from typing import Any

from .cli_render_parts.common import is_response
from .cli_render_parts.errors import render_error
from .cli_render_parts.fetch import render_fetch_response
from .cli_render_parts.listings import (
    render_branch_response,
    render_member_listing,
    render_snapshot_listing,
    render_stash_response,
    render_tag_listing,
)
from .cli_render_parts.log import (
    log_color_enabled,
    render_log_degradation,
    render_log_entry,
    render_log_record_json,
)
from .cli_render_parts.machine import (
    drop_connections,
    json_default,
    transport_human_lines,
    merge_response_json,
    operation_event_json,
)
from .cli_render_parts.merge import render_merge_response
from .cli_render_parts.push import error_human_lines, noop_reason_human_lines, unchecked_summary
from .cli_render_parts.status import render_status_porcelain, render_status_response
from .cli_render_parts.url_scheme import url_resolution_human_lines, url_scheme_summary

__all__ = [
    "json_default",
    "operation_event_json",
    "log_color_enabled",
    "render_error",
    "render_log_degradation",
    "render_log_entry",
    "render_log_record_json",
    "render_response",
]


def render_response(
    response: Any, *, json_mode: bool = False, local_paths: bool = False,
    porcelain: bool = False, show_transport: bool = False,
) -> str:
    envelope = getattr(response, "response", None)
    meta = getattr(envelope, "meta", None)
    if json_mode and not show_transport:
        drop_connections(meta)
    rendered = _render_response(response, json_mode=json_mode, local_paths=local_paths, porcelain=porcelain)
    if json_mode or porcelain or not show_transport:
        return rendered
    for line in url_resolution_human_lines(getattr(envelope, "members", None) or []):
        rendered += "\n" + line
    for line in noop_reason_human_lines(response):
        rendered += "\n" + line
    for line in transport_human_lines(getattr(meta, "transport", None) or []):
        rendered += "\n" + line
    return rendered


def _render_response(
    response: Any,
    *,
    json_mode: bool = False,
    local_paths: bool = False,
    porcelain: bool = False,
) -> str:
    if json_mode:
        value = (
            merge_response_json(response)
            if is_response(response, "MergeResponse", "merge")
            else response
        )
        return json.dumps(value, default=json_default, sort_keys=True)

    identities = getattr(response, "identities", None)
    if identities is not None:
        lines = [f"{entry.member_id}\t{entry.remote}\t{entry.private_key_path or '(unset)'}" for entry in identities]
        for member in response.response.members:
            if getattr(member.status, "name", None) == "planned":
                lines.append(f"{member.member_id}: planned (configuration unchanged)")
            if member.error is not None:
                lines.append(f"{member.member_id}\t{member.error.message}")
        return "\n".join(lines)

    snapshots = getattr(response, "snapshots", None)
    if snapshots is not None:
        return render_snapshot_listing(snapshots)

    tags = getattr(response, "tags", None)
    if tags is not None:
        return render_tag_listing(tags)

    if is_response(response, "LsResponse", "ls"):
        return render_member_listing(
            getattr(response, "members", None) or [],
            local_paths=local_paths,
        )

    workspace_git_status = getattr(response, "workspace_git_status", None)
    if workspace_git_status is not None:
        if porcelain:
            return render_status_porcelain(workspace_git_status)
        return render_status_response(response, workspace_git_status)

    if is_response(response, "MergeResponse", "merge"):
        return render_merge_response(response)

    repos = getattr(response, "repos", None)
    if repos is not None:
        # Branch and fetch both carry `repos`, so the response decides which
        # renderer sees them rather than the field's presence.
        if is_response(response, "FetchResponse", "fetch"):
            return render_fetch_response(response, repos)
        return render_branch_response(response, repos)

    bundles = getattr(response, "bundles", None)
    if bundles is not None:
        return render_stash_response(response, bundles)

    envelope = getattr(response, "response", None)
    meta = getattr(envelope, "meta", None)
    value = getattr(meta, "message", None) or getattr(
        meta,
        "aggregate_status",
        response,
    )
    text = value.name if isinstance(value, Enum) else str(value)
    # After the status or message line: the error of each failed or refused push row,
    # then the summaries, where the Rust CLI places the url scheme summary.
    members = getattr(envelope, "members", None) or []
    summaries = (url_scheme_summary(members), unchecked_summary(response))
    return "\n".join([text, *error_human_lines(response), *(summary for summary in summaries if summary)])
