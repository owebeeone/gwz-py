use std::sync::Arc;
use std::time::Duration;

use pyo3::prelude::*;

mod codec;
mod diff_logs;
mod dispatch;
mod error;
mod host;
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

/// The one terminal, which the module holds for all hosts.
#[pyclass(frozen)]
struct Terminal(gwz_core::git::SharedTerminal);

/// What one client owns: its connections to servers, its running work, and the records of
/// its operations.
#[pyclass(frozen)]
struct Host {
    owner: Arc<host::Owner>,
    terminal: gwz_core::git::SharedTerminal,
    /// The process that opened it.
    process: u32,
}

/// A child after a `fork` has the connections of its parent, but none of its threads: to
/// close them there would disturb the parent's or wait for a thread that is not there.
impl Drop for Host {
    fn drop(&mut self) {
        if self.process != std::process::id() {
            std::mem::forget(Arc::clone(&self.owner));
        }
    }
}

/// A `Host` that keeps the records of the last `keep_operations` that have ended, or of
/// all, and, if it may, connections for its next operation.
#[pyfunction]
#[pyo3(pass_module, signature = (keep_operations=None, keep_connections=true))]
fn open_host(
    module: &Bound<'_, PyModule>,
    keep_operations: Option<usize>,
    keep_connections: bool,
) -> PyResult<Host> {
    let terminal = module.getattr(TERMINAL)?;
    Ok(Host {
        owner: host::Owner::new(keep_operations, keep_connections),
        terminal: terminal.cast::<Terminal>()?.get().0.clone(),
        process: std::process::id(),
    })
}

#[pymethods]
impl Host {
    /// Takes no more work on, cancels what runs, waits for its end, for `timeout_ms` at
    /// most if given, and closes the connections. Returns whether all work has ended.
    #[pyo3(signature = (timeout_ms=None))]
    fn close(&self, py: Python<'_>, timeout_ms: Option<u64>) -> bool {
        let most = timeout_ms.map(Duration::from_millis);
        self.owner.away_waiting(py, || self.owner.close(most))
    }

    /// Waits until no call and no submitted operation runs and no thread is in a method
    /// but `close`, for `timeout_ms` at most if given. Returns whether it is so.
    #[pyo3(signature = (timeout_ms=None))]
    fn rests(&self, py: Python<'_>, timeout_ms: Option<u64>) -> bool {
        let most = timeout_ms.map(Duration::from_millis);
        self.owner
            .away_waiting(py, || self.owner.rests_and_all_are_back(most))
    }

    /// For the end of Python, in the thread that ends it: `close`, and waits until every
    /// other thread is back from here. Returns whether it is so, and then lets none come.
    fn end(&self, py: Python<'_>, timeout_ms: u64) -> bool {
        py.detach(|| self.owner.end(Duration::from_millis(timeout_ms)))
    }

    /// With `may_ask`, the call's programs may use the terminal.
    #[pyo3(signature = (method, request_message, response_message, request_bytes, cancel=None, may_ask=true))]
    #[allow(clippy::too_many_arguments, reason = "the last two have defaults")]
    fn call(
        &self,
        py: Python<'_>,
        method: &str,
        request_message: &str,
        response_message: &str,
        request_bytes: &[u8],
        cancel: Option<&Bound<'_, Cancel>>,
        may_ask: bool,
    ) -> PyResult<Vec<u8>> {
        let work = self.owner.begin(Cancel::of(cancel)).map_err(error::model)?;
        let terminal = may_ask.then(|| self.terminal.clone());
        let method = method.to_owned();
        let request_message = request_message.to_owned();
        let response_message = response_message.to_owned();
        let request_bytes = request_bytes.to_vec();

        self.owner.away(py, move || {
            // It ends after the programs, which hold connections.
            let work = work;
            let programs = shims::Programs {
                owner: Arc::clone(&work.owner),
                cancel: work.cancel.clone(),
                terminal,
            };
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

    #[pyo3(signature = (method, request_message, response_message, request_bytes, cancel=None))]
    fn submit(
        &self,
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
        let work = self.owner.begin(Cancel::of(cancel)).map_err(error::model)?;

        self.owner.away(py, move || {
            dispatch::submit(
                &method,
                &request_message,
                &response_message,
                &request_bytes,
                work,
            )
        })
    }

    fn subscribe_events(&self, operation_id: &str) -> PyResult<Vec<Vec<u8>>> {
        self.owner
            .records
            .events(operation_id)?
            .into_iter()
            .map(|event| codec::encode_message("encode OperationEvent", || event.to_cbor()))
            .collect()
    }

    fn wait_events(
        &self,
        py: Python<'_>,
        operation_id: &str,
        after_sequence: i64,
        timeout_ms: u64,
    ) -> PyResult<(Vec<Vec<u8>>, bool)> {
        let operation_id = operation_id.to_owned();
        self.owner.away(py, move || {
            let (events, complete) = self.owner.records.wait_events(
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
    #[pyo3(signature = (log_id, stream_id, cursor=None, max_records=None, max_bytes=None, timeout_ms=None))]
    fn diff_log_read(
        &self,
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
        self.owner.away(py, move || {
            let (records, next_cursor, state) = diff_logs::read(
                &self.owner.diffs,
                &log_id,
                &stream_id,
                cursor,
                max_records,
                max_bytes,
                timeout,
            )?;
            Ok((records, next_cursor, state.to_owned()))
        })
    }

    /// End a `diff.output` reader's stream (taut-shape D4): drop its held read and,
    /// under `stop_when=last_reader`, fire `ProducerStop` if it was the last reader,
    /// letting core release retained render state. Idempotent — an unknown/released
    /// `log_id` is a no-op, so a client's cancel/close path never fails.
    fn diff_log_end_stream(&self, log_id: &str, stream_id: &str) {
        diff_logs::end_stream(&self.owner.diffs, log_id, stream_id);
    }

    /// Read one bounded batch from the commit-history output spool.
    #[pyo3(signature = (log_id, cursor=None, max_records=None))]
    fn log_output_read(
        &self,
        py: Python<'_>,
        log_id: &str,
        cursor: Option<u64>,
        max_records: Option<u32>,
    ) -> PyResult<(Vec<Vec<u8>>, u64, String)> {
        let log_id = log_id.to_owned();
        self.owner.away(py, move || {
            let (records, next_cursor, state) =
                log_outputs::read(&self.owner.logs, &log_id, cursor, max_records)?;
            Ok((records, next_cursor, state.to_owned()))
        })
    }

    /// Idempotently release a commit-history output and its anonymous spool.
    fn log_output_release(&self, log_id: &str) {
        self.owner.logs.release(log_id);
    }

    fn operation_result(&self, py: Python<'_>, operation_id: &str) -> PyResult<Vec<u8>> {
        let operation_id = operation_id.to_owned();
        // The wait must not hold the GIL: it would freeze every Python thread, and
        // a failing worker, which needs the GIL to build its error, would deadlock
        // with the waiter.
        self.owner.away(py, move || {
            let result = self.owner.records.result(&operation_id)?;
            codec::encode_message("encode OperationResult", || result.to_cbor())
        })
    }

    fn try_operation_result(&self, operation_id: &str) -> PyResult<Option<Vec<u8>>> {
        self.owner
            .records
            .try_result(operation_id)?
            .map(|result| codec::encode_message("encode OperationResult", || result.to_cbor()))
            .transpose()
    }

    fn merge_operation_response(&self, py: Python<'_>, operation_id: &str) -> PyResult<Vec<u8>> {
        let operation_id = operation_id.to_owned();
        self.owner.away(py, move || {
            let response = self.owner.records.merge_response(&operation_id)?;
            codec::encode_message("encode MergeResponse", || response.to_cbor())
        })
    }
}

/// Ends the process as the core of the GWZ that has started it: see `dispatch::remote`.
#[pyfunction]
fn serve_core(py: Python<'_>, terminal: bool) {
    py.detach(|| {
        let terminal = terminal.then(Default::default);
        let served = gwz_core::workspace_ops::be_the_core(version(), terminal);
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
    module.add_class::<Host>()?;
    module.add_function(wrap_pyfunction!(open_host, module)?)?;
    module.add(
        TERMINAL,
        Bound::new(module.py(), Terminal(Default::default()))?,
    )?;
    module.add_function(wrap_pyfunction!(serve_core, module)?)?;
    Ok(())
}
