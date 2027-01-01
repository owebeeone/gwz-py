mod branch_stash;
mod diff;
mod git_mutation;
mod local_family;
mod log;
mod materialize;
mod merge;
mod read;
mod remote;

use std::cell::OnceCell;
use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::thread;

use pyo3::PyResult;

use crate::host::Work;
use crate::{codec, error, operations, shims};

/// Where a request was made from and, when `submit` accepted it, the record
/// that submit began for it.
pub(crate) struct Caller<'a> {
    pub(crate) cwd: &'a Path,
    pub(crate) submitted: Option<&'a operations::OperationRecorder>,
    pub(crate) programs: &'a shims::Programs,
}

/// Where a submitted request was made from, and its place among its owner's work, which
/// it keeps until the end.
struct Origin {
    work: Work,
    cwd: PathBuf,
}

/// The caller's directory for a request, taken only from its metadata, never
/// from this process's working directory. It is read only after a method has
/// been routed, so an unknown method is reported as unsupported first.
fn request_directory(request_bytes: &[u8]) -> PyResult<PathBuf> {
    let cbor = codec::decode_cbor(request_bytes)?;
    let meta = codec::catch_protocol("decode request metadata", || {
        gwz_core::RequestMeta::from_cbor(cbor.try_get(1)?)
    })?
    .map_err(|_| error::protocol("decode request metadata failed"))?;
    gwz_core::workspace_ops::caller_directory(&meta).map_err(error::model)
}

fn uses_no_directory(method: &str) -> bool {
    matches!(
        method,
        "configure_transport_runtime" | "transport_capabilities"
    )
}

/// Runs one method. `submitted` is the caller a submit already derived; a plain
/// call has none, and its caller is the request's own, with `programs`.
pub(crate) fn call(
    method: &str,
    request_message: &str,
    response_message: &str,
    request_bytes: &[u8],
    submitted: Option<Caller<'_>>,
    programs: &shims::Programs,
) -> PyResult<Vec<u8>> {
    if uses_no_directory(method) {
        return read::call_transport(method, request_message, response_message, request_bytes);
    }
    let own = OnceCell::new();
    let caller = || match &submitted {
        Some(caller) => Ok(Caller { ..*caller }),
        None => request_directory(request_bytes).map(|directory| Caller {
            cwd: own.get_or_init(|| directory),
            submitted: None,
            programs,
        }),
    };
    match method {
        "remote_identity"
        | "create_workspace"
        | "add_existing_repo"
        | "create_repo"
        | "repo_sync"
        | "detach_repo_member"
        | "status"
        | "ls"
        | "resolve_forall_targets"
        | "list_snapshots" => read::call(
            method,
            request_message,
            response_message,
            request_bytes,
            &caller()?,
        ),
        "init_from_sources" | "materialize" | "clone_workspace" | "clone_repo_member"
        | "pull_head" | "pull_snapshot" | "push" | "fetch" | "tag" => remote::call(
            method,
            request_message,
            response_message,
            request_bytes,
            &caller()?,
        ),
        "attach_repo_member" | "snapshot" | "capture" => materialize::call(
            method,
            request_message,
            response_message,
            request_bytes,
            &caller()?,
        ),
        "commit" | "stage" => git_mutation::call(
            method,
            request_message,
            response_message,
            request_bytes,
            &caller()?,
        ),
        "branch" | "stash" => branch_stash::call(
            method,
            request_message,
            response_message,
            request_bytes,
            caller()?.cwd,
        ),
        "merge" => merge::call(
            method,
            request_message,
            response_message,
            request_bytes,
            &caller()?,
        ),
        "diff" => diff::call(
            method,
            request_message,
            response_message,
            request_bytes,
            &caller()?,
        ),
        "log" => log::call(
            method,
            request_message,
            response_message,
            request_bytes,
            &caller()?,
        ),
        "clone_local_workspace" | "local_family" => local_family::call(
            method,
            request_message,
            response_message,
            request_bytes,
            &caller()?,
        ),
        other => Err(error::unsupported_method(other)),
    }
}

pub(crate) fn submit(
    method: &str,
    request_message: &str,
    response_message: &str,
    request_bytes: &[u8],
    work: Work,
) -> PyResult<Vec<u8>> {
    let origin = || request_directory(request_bytes).map(|cwd| Origin { work, cwd });
    match method {
        "init_from_sources" => submit_init_from_sources(
            method,
            request_message,
            response_message,
            request_bytes,
            origin()?,
        ),
        "materialize" => submit_materialize(
            method,
            request_message,
            response_message,
            request_bytes,
            origin()?,
        ),
        "clone_workspace" => submit_clone_workspace(
            method,
            request_message,
            response_message,
            request_bytes,
            origin()?,
        ),
        "clone_repo_member" => submit_clone_repo_member(
            method,
            request_message,
            response_message,
            request_bytes,
            origin()?,
        ),
        "pull_head" => submit_pull_head(
            method,
            request_message,
            response_message,
            request_bytes,
            origin()?,
        ),
        "pull_snapshot" => submit_pull_snapshot(
            method,
            request_message,
            response_message,
            request_bytes,
            origin()?,
        ),
        "push" => submit_push(
            method,
            request_message,
            response_message,
            request_bytes,
            origin()?,
        ),
        "fetch" => submit_fetch(
            method,
            request_message,
            response_message,
            request_bytes,
            origin()?,
        ),
        "merge" => merge::submit(
            method,
            request_message,
            response_message,
            request_bytes,
            origin()?,
        ),
        "clone_local_workspace" => local_family::submit(
            method,
            request_message,
            response_message,
            request_bytes,
            origin()?,
        ),
        other => Err(error::unsupported_method(other)),
    }
}

fn submit_init_from_sources(
    method: &str,
    request_message: &str,
    response_message: &str,
    request_bytes: &[u8],
    origin: Origin,
) -> PyResult<Vec<u8>> {
    codec::require_request(method, request_message, "InitFromSourcesRequest")?;
    codec::require_response(method, response_message, "InitFromSourcesResponse")?;
    let request = codec::decode_message(request_bytes, "decode InitFromSourcesRequest", |cbor| {
        gwz_core::InitFromSourcesRequest::from_cbor(cbor)
    })?;
    submit_accepted(
        method,
        request_message,
        response_message,
        request_bytes,
        origin,
        &request.meta,
        gwz_core::ActionKind::InitFromSources,
        |response| gwz_core::InitFromSourcesResponse { response }.to_cbor(),
    )
}

fn submit_materialize(
    method: &str,
    request_message: &str,
    response_message: &str,
    request_bytes: &[u8],
    origin: Origin,
) -> PyResult<Vec<u8>> {
    codec::require_request(method, request_message, "MaterializeRequest")?;
    codec::require_response(method, response_message, "MaterializeResponse")?;
    let request = codec::decode_message(request_bytes, "decode MaterializeRequest", |cbor| {
        gwz_core::MaterializeRequest::from_cbor(cbor)
    })?;
    submit_accepted(
        method,
        request_message,
        response_message,
        request_bytes,
        origin,
        &request.meta,
        gwz_core::ActionKind::Materialize,
        |response| gwz_core::MaterializeResponse { response }.to_cbor(),
    )
}

fn submit_clone_workspace(
    method: &str,
    request_message: &str,
    response_message: &str,
    request_bytes: &[u8],
    origin: Origin,
) -> PyResult<Vec<u8>> {
    codec::require_request(method, request_message, "CloneWorkspaceRequest")?;
    codec::require_response(method, response_message, "CloneWorkspaceResponse")?;
    let request = codec::decode_message(request_bytes, "decode CloneWorkspaceRequest", |cbor| {
        gwz_core::CloneWorkspaceRequest::from_cbor(cbor)
    })?;
    submit_accepted(
        method,
        request_message,
        response_message,
        request_bytes,
        origin,
        &request.meta,
        gwz_core::ActionKind::CloneWorkspace,
        |response| gwz_core::CloneWorkspaceResponse { response }.to_cbor(),
    )
}

fn submit_clone_repo_member(
    method: &str,
    request_message: &str,
    response_message: &str,
    request_bytes: &[u8],
    origin: Origin,
) -> PyResult<Vec<u8>> {
    codec::require_request(method, request_message, "CloneRepoMemberRequest")?;
    codec::require_response(method, response_message, "CloneRepoMemberResponse")?;
    let request = codec::decode_message(request_bytes, "decode CloneRepoMemberRequest", |cbor| {
        gwz_core::CloneRepoMemberRequest::from_cbor(cbor)
    })?;
    submit_accepted(
        method,
        request_message,
        response_message,
        request_bytes,
        origin,
        &request.meta,
        gwz_core::ActionKind::CloneRepoMember,
        |response| gwz_core::CloneRepoMemberResponse { response }.to_cbor(),
    )
}

fn submit_pull_head(
    method: &str,
    request_message: &str,
    response_message: &str,
    request_bytes: &[u8],
    origin: Origin,
) -> PyResult<Vec<u8>> {
    codec::require_request(method, request_message, "PullHeadRequest")?;
    codec::require_response(method, response_message, "PullHeadResponse")?;
    let request = codec::decode_message(request_bytes, "decode PullHeadRequest", |cbor| {
        gwz_core::PullHeadRequest::from_cbor(cbor)
    })?;
    submit_accepted(
        method,
        request_message,
        response_message,
        request_bytes,
        origin,
        &request.meta,
        gwz_core::ActionKind::PullHead,
        |response| gwz_core::PullHeadResponse { response }.to_cbor(),
    )
}

fn submit_pull_snapshot(
    method: &str,
    request_message: &str,
    response_message: &str,
    request_bytes: &[u8],
    origin: Origin,
) -> PyResult<Vec<u8>> {
    codec::require_request(method, request_message, "PullSnapshotRequest")?;
    codec::require_response(method, response_message, "PullSnapshotResponse")?;
    let request = codec::decode_message(request_bytes, "decode PullSnapshotRequest", |cbor| {
        gwz_core::PullSnapshotRequest::from_cbor(cbor)
    })?;
    submit_accepted(
        method,
        request_message,
        response_message,
        request_bytes,
        origin,
        &request.meta,
        gwz_core::ActionKind::PullSnapshot,
        |response| gwz_core::PullSnapshotResponse { response }.to_cbor(),
    )
}

fn submit_push(
    method: &str,
    request_message: &str,
    response_message: &str,
    request_bytes: &[u8],
    origin: Origin,
) -> PyResult<Vec<u8>> {
    codec::require_request(method, request_message, "PushRequest")?;
    codec::require_response(method, response_message, "PushResponse")?;
    let request = codec::decode_message(request_bytes, "decode PushRequest", |cbor| {
        gwz_core::PushRequest::from_cbor(cbor)
    })?;
    submit_accepted(
        method,
        request_message,
        response_message,
        request_bytes,
        origin,
        &request.meta,
        gwz_core::ActionKind::Push,
        |response| gwz_core::PushResponse { response }.to_cbor(),
    )
}

/// `gwz fetch` accepted asynchronously. The accepted envelope carries no
/// `repos` rows: they are the finished operation's answer, read back through
/// `operation.result`, exactly as push's member rows are.
fn submit_fetch(
    method: &str,
    request_message: &str,
    response_message: &str,
    request_bytes: &[u8],
    origin: Origin,
) -> PyResult<Vec<u8>> {
    codec::require_request(method, request_message, "FetchRequest")?;
    codec::require_response(method, response_message, "FetchResponse")?;
    let request = codec::decode_message(request_bytes, "decode FetchRequest", |cbor| {
        gwz_core::FetchRequest::from_cbor(cbor)
    })?;
    submit_accepted(
        method,
        request_message,
        response_message,
        request_bytes,
        origin,
        &request.meta,
        gwz_core::ActionKind::Fetch,
        |response| {
            gwz_core::FetchResponse {
                response,
                repos: None,
            }
            .to_cbor()
        },
    )
}

#[allow(clippy::too_many_arguments)]
fn submit_accepted(
    method: &str,
    request_message: &str,
    response_message: &str,
    request_bytes: &[u8],
    origin: Origin,
    meta: &gwz_core::RequestMeta,
    action: gwz_core::ActionKind,
    encode_response: impl FnOnce(gwz_core::ResponseEnvelope) -> gwz_core::Cbor,
) -> PyResult<Vec<u8>> {
    let operation_id = shims::operation_id(&meta.request_id);
    // Refused before any effect while another operation with this request
    // ID is live.
    let recorder = origin.work.owner.records.begin(&operation_id);
    let recorder = recorder.map_err(error::model)?;
    let envelope = gwz_core::ResponseEnvelope {
        meta: gwz_core::ResponseMeta {
            transport: None,
            request_id: meta.request_id.clone(),
            schema_version: meta.schema_version.clone(),
            action,
            aggregate_status: gwz_core::AggregateStatus::Accepted,
            operation_id: Some(operation_id),
            message: None,
            attribution: meta.attribution.clone(),
        },
        members: Vec::new(),
        errors: Vec::new(),
    };
    spawn_call(
        method,
        request_message,
        response_message,
        request_bytes,
        recorder,
        meta.request_id.clone(),
        meta.schema_version.clone(),
        action,
        origin,
    );
    codec::encode_message("encode accepted response", || encode_response(envelope))
}

#[allow(clippy::too_many_arguments)]
fn spawn_call(
    method: &str,
    request_message: &str,
    response_message: &str,
    request_bytes: &[u8],
    recorder: operations::OperationRecorder,
    request_id: String,
    schema_version: String,
    action: gwz_core::ActionKind,
    origin: Origin,
) {
    let method = method.to_owned();
    let request_message = request_message.to_owned();
    let response_message = response_message.to_owned();
    let request_bytes = request_bytes.to_vec();
    thread::spawn(move || {
        // The handler reports to the record this submit began.
        let Origin { work, cwd } = origin;
        let programs = shims::Programs {
            owner: Arc::clone(&work.owner),
            cancel: work.cancel.clone(),
            terminal: None,
        };
        let caller = Caller {
            cwd: &cwd,
            submitted: Some(&recorder),
            programs: &programs,
        };
        if let Err(err) = call(
            &method,
            &request_message,
            &response_message,
            &request_bytes,
            Some(caller),
            &programs,
        ) {
            let _ = recorder.finish_error(request_id, schema_version, action, error::record(&err));
        }
    });
}
