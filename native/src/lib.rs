use std::time::Duration;

use pyo3::prelude::*;

mod codec;
mod diff_logs;
mod dispatch;
mod error;
mod log_outputs;
mod operations;
mod shims;

/// The module's name for its [`Terminal`].
const TERMINAL: &str = "_terminal";

#[pyfunction]
fn health() -> &'static str {
    "ok"
}

#[pyfunction]
fn version() -> &'static str {
    gwz_core::version()
}

#[pyfunction]
fn provenance() -> &'static str {
    gwz_core::BUILD_PROVENANCE
}

/// Ends the calls and submitted operations it is given to: their programs, which
/// are `git commit` and `git tag` with their hooks and signers, and their work with
/// remotes. It works once: a call that is given it afterwards starts neither.
///
/// A connection to a server ends at once. libgit2 cannot be stopped while it is at work
/// with a repository in a folder, and the call returns when libgit2 does.
#[pyclass(frozen)]
struct Cancel(gwz_core::git::Cancel);

#[pymethods]
impl Cancel {
    #[new]
    fn new() -> Self {
        Self(gwz_core::git::Cancel::new())
    }

    /// Returns whether a call was at such work. It then reports what it has done,
    /// or fails, with the code `Cancelled`.
    fn cancel(&self, py: Python<'_>) -> bool {
        py.detach(|| self.0.cancel())
    }

    /// Whether it has been used, by a Ctrl-C that reached the program as well.
    fn is_cancelled(&self) -> bool {
        self.0.is_cancelled()
    }
}

impl Cancel {
    fn of(given: Option<&Bound<'_, Self>>) -> gwz_core::git::Cancel {
        given.map_or_else(gwz_core::git::Cancel::new, |cancel| cancel.get().0.clone())
    }
}

/// The one terminal, which the module holds for all calls.
#[pyclass(frozen)]
struct Terminal(gwz_core::git::SharedTerminal);

/// With `may_ask`, the call's programs may use the terminal.
#[pyfunction]
#[pyo3(pass_module, signature = (method, request_message, response_message, request_bytes, cancel=None, may_ask=true))]
#[allow(clippy::too_many_arguments, reason = "the last two have defaults")]
fn call(
    module: &Bound<'_, PyModule>,
    method: &str,
    request_message: &str,
    response_message: &str,
    request_bytes: &[u8],
    cancel: Option<&Bound<'_, Cancel>>,
    may_ask: bool,
) -> PyResult<Vec<u8>> {
    let terminal = module.getattr(TERMINAL)?;
    let programs = shims::Programs {
        cancel: Cancel::of(cancel),
        terminal: may_ask.then_some(terminal.cast::<Terminal>()?.get().0.clone()),
    };
    let method = method.to_owned();
    let request_message = request_message.to_owned();
    let response_message = response_message.to_owned();
    let request_bytes = request_bytes.to_vec();

    module.py().detach(move || {
        // Dispatch takes the caller's directory from the request itself.
        dispatch::call(
            &method,
            &request_message,
            &response_message,
            &request_bytes,
            None,
            &programs,
        )
    })
}

#[pyfunction]
#[pyo3(signature = (method, request_message, response_message, request_bytes, cancel=None))]
fn submit(
    py: Python<'_>,
    method: &str,
    request_message: &str,
    response_message: &str,
    request_bytes: &[u8],
    cancel: Option<&Bound<'_, Cancel>>,
) -> PyResult<Vec<u8>> {
    let method = method.to_owned();
    let request_message = request_message.to_owned();
    let response_message = response_message.to_owned();
    let request_bytes = request_bytes.to_vec();
    let cancel = Cancel::of(cancel);

    py.detach(move || {
        dispatch::submit(
            &method,
            &request_message,
            &response_message,
            &request_bytes,
            cancel,
        )
    })
}

#[pyfunction]
fn subscribe_events(operation_id: &str) -> PyResult<Vec<Vec<u8>>> {
    operations::events(operation_id)?
        .into_iter()
        .map(|event| codec::encode_message("encode OperationEvent", || event.to_cbor()))
        .collect()
}

#[pyfunction]
fn wait_events(
    py: Python<'_>,
    operation_id: &str,
    after_sequence: i64,
    timeout_ms: u64,
) -> PyResult<(Vec<Vec<u8>>, bool)> {
    let operation_id = operation_id.to_owned();
    py.detach(move || {
        let (events, complete) = operations::wait_events(
            &operation_id,
            after_sequence,
            Duration::from_millis(timeout_ms),
        )?;
        let event_bytes = events
            .into_iter()
            .map(|event| codec::encode_message("encode OperationEvent", || event.to_cbor()))
            .collect::<PyResult<Vec<_>>>()?;
        Ok((event_bytes, complete))
    })
}

/// Blocking read against a `diff.output` log by `log_id` (the byte-bearing patch
/// stream minted by a `diff` call). Runs under `py.detach` because a held read
/// blocks the calling thread on the log's condvar until the producer releases
/// data / seals / closes. Returns `(records, next_cursor, state)` where `records`
/// are the opaque taut-encoded `DiffOutputRecord` payloads (NUL-safe `PyBytes`),
/// `next_cursor` is the always-present resume position (taut-shape D8), and
/// `state` is the delivery state token (`data` / `would_block` / `eof` /
/// `closed` / `failed` / `expired`). `cursor = None` reads from the first record;
/// `timeout_ms = None` (or negative) blocks, `Some(0)` probes.
// The arg list mirrors the taut-shape LogReadRequest surface 1:1 (log_id +
// stream_id + cursor + the two batch bounds + timeout), so it is a deliberate
// wide pyfunction signature rather than a struct-worthy group.
#[allow(clippy::too_many_arguments)]
#[pyfunction]
#[pyo3(signature = (log_id, stream_id, cursor=None, max_records=None, max_bytes=None, timeout_ms=None))]
fn diff_log_read(
    py: Python<'_>,
    log_id: &str,
    stream_id: &str,
    cursor: Option<u64>,
    max_records: Option<u32>,
    max_bytes: Option<u64>,
    timeout_ms: Option<i64>,
) -> PyResult<(Vec<Vec<u8>>, u64, String)> {
    let log_id = log_id.to_owned();
    let stream_id = stream_id.to_owned();
    let timeout = diff_logs::timeout_from_ms(timeout_ms);
    py.detach(move || {
        let (records, next_cursor, state) =
            diff_logs::read(&log_id, &stream_id, cursor, max_records, max_bytes, timeout)?;
        Ok((records, next_cursor, state.to_owned()))
    })
}

/// End a `diff.output` reader's stream (taut-shape D4): drop its held read and,
/// under `stop_when=last_reader`, fire `ProducerStop` if it was the last reader,
/// letting core release retained render state. Idempotent — an unknown/released
/// `log_id` is a no-op, so a client's cancel/close path never fails.
#[pyfunction]
fn diff_log_end_stream(log_id: &str, stream_id: &str) {
    diff_logs::end_stream(log_id, stream_id);
}

/// Read one bounded batch from the commit-history output spool.
#[pyfunction]
#[pyo3(signature = (log_id, cursor=None, max_records=None))]
fn log_output_read(
    py: Python<'_>,
    log_id: &str,
    cursor: Option<u64>,
    max_records: Option<u32>,
) -> PyResult<(Vec<Vec<u8>>, u64, String)> {
    let log_id = log_id.to_owned();
    py.detach(move || {
        let (records, next_cursor, state) = log_outputs::read(&log_id, cursor, max_records)?;
        Ok((records, next_cursor, state.to_owned()))
    })
}

/// Idempotently release a commit-history output and its anonymous spool.
#[pyfunction]
fn log_output_release(log_id: &str) {
    log_outputs::release(log_id);
}

#[pyfunction]
fn operation_result(py: Python<'_>, operation_id: &str) -> PyResult<Vec<u8>> {
    let operation_id = operation_id.to_owned();
    // The wait must not hold the GIL: it would freeze every Python thread, and
    // a failing worker, which needs the GIL to build its error, would deadlock
    // with the waiter.
    py.detach(move || {
        let result = operations::result(&operation_id)?;
        codec::encode_message("encode OperationResult", || result.to_cbor())
    })
}

#[pyfunction]
fn try_operation_result(operation_id: &str) -> PyResult<Option<Vec<u8>>> {
    operations::try_result(operation_id)?
        .map(|result| codec::encode_message("encode OperationResult", || result.to_cbor()))
        .transpose()
}

#[pyfunction]
fn merge_operation_response(py: Python<'_>, operation_id: &str) -> PyResult<Vec<u8>> {
    let operation_id = operation_id.to_owned();
    py.detach(move || {
        let response = operations::merge_response(&operation_id)?;
        codec::encode_message("encode MergeResponse", || response.to_cbor())
    })
}

/// Ends the process as the core of the GWZ that has started it: see `dispatch::remote`.
#[pyfunction]
fn serve_core(py: Python<'_>, terminal: bool) {
    py.detach(|| {
        let home = gwz_ssh::Settings::from_environment(None).map(|settings| settings.home);
        let terminal = terminal.then(Default::default);
        let served = gwz_core::workspace_ops::be_the_core(version(), home, terminal);
        if let Err(Some(problem)) = &served {
            eprintln!("gwz core: {problem}");
        }
        std::process::exit(served.is_err().into());
    })
}

#[pymodule]
fn _gwz_core(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_function(wrap_pyfunction!(health, module)?)?;
    module.add_function(wrap_pyfunction!(version, module)?)?;
    module.add_function(wrap_pyfunction!(provenance, module)?)?;
    module.add_class::<Cancel>()?;
    module.add(
        TERMINAL,
        Bound::new(module.py(), Terminal(Default::default()))?,
    )?;
    module.add_function(wrap_pyfunction!(call, module)?)?;
    module.add_function(wrap_pyfunction!(serve_core, module)?)?;
    module.add_function(wrap_pyfunction!(submit, module)?)?;
    module.add_function(wrap_pyfunction!(subscribe_events, module)?)?;
    module.add_function(wrap_pyfunction!(wait_events, module)?)?;
    module.add_function(wrap_pyfunction!(operation_result, module)?)?;
    module.add_function(wrap_pyfunction!(try_operation_result, module)?)?;
    module.add_function(wrap_pyfunction!(merge_operation_response, module)?)?;
    module.add_function(wrap_pyfunction!(diff_log_read, module)?)?;
    module.add_function(wrap_pyfunction!(diff_log_end_stream, module)?)?;
    module.add_function(wrap_pyfunction!(log_output_read, module)?)?;
    module.add_function(wrap_pyfunction!(log_output_release, module)?)?;
    Ok(())
}
