use pyo3::PyResult;

use super::Caller;

use crate::codec;
use crate::{error, shims};

pub(crate) fn call(
    method: &str,
    request_message: &str,
    response_message: &str,
    request_bytes: &[u8],
    caller: &Caller<'_>,
) -> PyResult<Vec<u8>> {
    match method {
        "attach_repo_member" => call_attach_repo_member(
            method,
            request_message,
            response_message,
            request_bytes,
            caller,
        ),
        "snapshot" => call_snapshot(
            method,
            request_message,
            response_message,
            request_bytes,
            caller.cwd,
        ),
        "capture" => call_capture(
            method,
            request_message,
            response_message,
            request_bytes,
            caller.cwd,
        ),
        other => error::unsupported(other),
    }
}

fn call_attach_repo_member(
    method: &str,
    request_message: &str,
    response_message: &str,
    request_bytes: &[u8],
    caller: &Caller<'_>,
) -> PyResult<Vec<u8>> {
    codec::require_request(method, request_message, "AttachRepoMemberRequest")?;
    codec::require_response(method, response_message, "AttachRepoMemberResponse")?;

    let request = codec::decode_message(request_bytes, "decode AttachRepoMemberRequest", |cbor| {
        gwz_core::AttachRepoMemberRequest::from_cbor(cbor)
    })?;
    let request_id = request.meta.request_id.clone();
    let start = caller.cwd;
    let (response, recorder) =
        shims::backend_with_events(&request_id, caller, |backend, operation_id, events| {
            gwz_core::workspace_ops::handle_attach_repo_member(
                backend,
                start,
                request,
                operation_id,
                events,
            )
        })?;
    recorder.finish(&response.response)?;
    codec::encode_message("encode AttachRepoMemberResponse", || response.to_cbor())
}

fn call_snapshot(
    method: &str,
    request_message: &str,
    response_message: &str,
    request_bytes: &[u8],
    caller_cwd: &std::path::Path,
) -> PyResult<Vec<u8>> {
    codec::require_request(method, request_message, "SnapshotRequest")?;
    codec::require_response(method, response_message, "SnapshotResponse")?;

    let request = codec::decode_message(request_bytes, "decode SnapshotRequest", |cbor| {
        gwz_core::SnapshotRequest::from_cbor(cbor)
    })?;
    let request_id = request.meta.request_id.clone();
    let start = caller_cwd;
    let response = shims::backend(&request_id, |backend, operation_id| {
        gwz_core::workspace_ops::handle_snapshot(backend, start, request, operation_id)
    })?;
    codec::encode_message("encode SnapshotResponse", || response.to_cbor())
}

fn call_capture(
    method: &str,
    request_message: &str,
    response_message: &str,
    request_bytes: &[u8],
    caller_cwd: &std::path::Path,
) -> PyResult<Vec<u8>> {
    codec::require_request(method, request_message, "CaptureRequest")?;
    codec::require_response(method, response_message, "CaptureResponse")?;

    let request = codec::decode_message(request_bytes, "decode CaptureRequest", |cbor| {
        gwz_core::CaptureRequest::from_cbor(cbor)
    })?;
    let request_id = request.meta.request_id.clone();
    let start = caller_cwd;
    let response = shims::backend(&request_id, |backend, operation_id| {
        gwz_core::workspace_ops::handle_capture(backend, start, request, operation_id)
    })?;
    codec::encode_message("encode CaptureResponse", || response.to_cbor())
}
