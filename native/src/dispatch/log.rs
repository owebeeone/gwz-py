//! Unified commit-log dispatch through the public operation seam.

use pyo3::PyResult;

use super::Caller;
use crate::{codec, error, shims};

pub(crate) fn call(
    method: &str,
    request_message: &str,
    response_message: &str,
    request_bytes: &[u8],
    caller: &Caller<'_>,
) -> PyResult<Vec<u8>> {
    match method {
        "log" => call_log(
            method,
            request_message,
            response_message,
            request_bytes,
            caller,
        ),
        other => error::unsupported(other),
    }
}

fn call_log(
    method: &str,
    request_message: &str,
    response_message: &str,
    request_bytes: &[u8],
    caller: &Caller<'_>,
) -> PyResult<Vec<u8>> {
    codec::require_request(method, request_message, "LogRequest")?;
    codec::require_response(method, response_message, "LogResponse")?;
    let request = codec::decode_message(request_bytes, "decode LogRequest", |cbor| {
        gwz_core::LogRequest::from_cbor(cbor)
    })?;
    let request_id = request.meta.request_id.clone();
    let start = caller.cwd;
    let response = shims::no_backend(&request_id, |operation_id| {
        gwz_core::operation::handle_log(start, request, operation_id, &caller.programs.owner.logs)
    })?;
    caller.programs.owner.made_log(&response.output.log_id);
    codec::encode_message("encode LogResponse", || response.to_cbor())
}
