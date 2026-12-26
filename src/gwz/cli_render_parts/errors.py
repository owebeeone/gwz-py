from __future__ import annotations

import json
import re
from typing import Any

from ..protocol.generated import OperationResult
from .common import enum_label
from .machine import merge_error_json, record_context_json, drop_connections, json_default, transport_human_lines


def render_error(
    error: BaseException, *, json_mode: bool = False, show_transport: bool = False
) -> str:
    meta = getattr(error, "response_meta", None)
    if json_mode:
        if not show_transport:
            drop_connections(meta)
        operation_errors = getattr(error, "member_errors", None) or []
        if operation_errors:
            errors = [merge_error_json(item) for item in operation_errors]
        else:
            errors = [exception_error_json(error)]
        return json.dumps(
            {
                "kind": "response",
                "meta": meta,
                "members": [],
                "errors": errors,
                "workspace_git_status": None,
            },
            sort_keys=True,
            default=json_default,
        )
    text = str(error)
    result = getattr(error, "response", None)
    if isinstance(result, OperationResult) and result.errors and not result.members:
        # No row says why.
        reason = result.errors[0]
        text = f"{enum_label(reason.code)}: {reason.message}"
    lines = [f"gwz: {text}"]
    if show_transport:
        lines.extend(transport_human_lines(getattr(meta, "transport", None) or []))
    return "\n".join(lines)


def exception_error_json(error: BaseException) -> dict[str, Any]:
    rendered_message = str(error)
    match = re.search(r"(?:^|: )([A-Z][A-Za-z0-9]+): (.*)$", rendered_message)
    code = getattr(error, "code", None) or (match.group(1) if match else None)
    message = getattr(error, "machine_message", None) or (
        match.group(2) if match else rendered_message
    )
    member_id = getattr(error, "member_id", None)
    member_path = getattr(error, "member_path", None)
    target_kind = getattr(error, "target_kind", None)
    if target_kind is None and (member_id is not None or member_path is not None):
        target_kind = "Root" if member_id == "@root" and member_path == "." else "Member"
    return {
        "code": code,
        "message": message,
        "member_id": member_id,
        "member_path": member_path,
        "target_kind": enum_label(target_kind) if target_kind is not None else None,
        "detail": getattr(error, "detail", None),
        "record_context": record_context_json(
            getattr(error, "record_context", None)
        ),
    }
