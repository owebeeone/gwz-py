use std::sync::Arc;

use gwz_connect::{Connector, Several};
use gwz_http::Http;
use gwz_ssh::Ssh;
use pyo3::exceptions::PyUserWarning;
use pyo3::prelude::*;

use crate::{dispatch::Caller, error, operations};

pub(crate) fn operation_id(request_id: &str) -> String {
    format!("op_{request_id}")
}

pub(crate) fn no_backend<T>(
    request_id: &str,
    handler: impl FnOnce(String) -> gwz_core::model::ModelResult<T>,
) -> PyResult<T> {
    handler(operation_id(request_id)).map_err(error::model)
}

/// Gives Python's `UserWarning`. The thread of the call may do so, as no handler holds
/// the interpreter. A program that makes errors of warnings sees one in its hook for
/// errors that nobody can catch, and the call goes on.
fn warn(text: &str) {
    Python::attach(|py| {
        let text = std::ffi::CString::new(text).unwrap_or_default();
        if let Err(error) = PyErr::warn(py, &py.get_type::<PyUserWarning>(), &text, 1) {
            error.write_unraisable(py, None);
        }
    });
}

/// What a call needs that can be cancelled, and whose `git` may ask something if
/// there is a terminal.
#[derive(Default)]
pub(crate) struct Programs {
    pub(crate) cancel: gwz_core::git::Cancel,
    pub(crate) terminal: Option<gwz_core::git::SharedTerminal>,
}

/// What reaches remotes, for one operation. Its connections end with it, however long the
/// process goes on.
pub(crate) struct Remotes {
    pub(crate) connector: Arc<dyn Connector>,
    pub(crate) home: Option<std::path::PathBuf>,
}

impl Remotes {
    pub(crate) fn new() -> Self {
        let silence = gwz_core::git::server_silence();
        let http = gwz_http::Settings::from_environment(silence, env!("CARGO_PKG_VERSION"));
        let ssh = gwz_ssh::Settings::from_environment(silence);
        let home = ssh.as_ref().map(|settings| settings.home.clone());
        let http = Http::new(http).warning(warn);
        let rules = home.clone();
        let http = http.ruled_by(move || gwz_core::git::sign_in_rules(rules.as_deref()));
        let mut connectors: Vec<Arc<dyn Connector>> = vec![Arc::new(http)];
        connectors.extend(ssh.map(|ssh| Arc::new(Ssh::new(ssh)) as Arc<dyn Connector>));
        Self {
            connector: Arc::new(Several(connectors)),
            home,
        }
    }
}

impl Programs {
    fn backend(&self) -> gwz_core::git::Git2Backend {
        self.backend_reaching(&Remotes::new())
    }

    pub(crate) fn backend_reaching(&self, remotes: &Remotes) -> gwz_core::git::Git2Backend {
        let backend =
            gwz_core::git::Git2Backend::for_operation(self.cancel.clone(), self.terminal.clone())
                .reaching_remotes_through(Arc::clone(&remotes.connector));
        match &remotes.home {
            Some(home) => backend.with_home(home.clone()),
            None => backend,
        }
    }

    /// For the calls to remotes. Each is waited for: the process goes on.
    pub(crate) fn call(&self) -> gwz_core::git::CallContext {
        gwz_core::git::CallContext::new(self.cancel.clone(), None)
    }
}

/// As [`backend`], for `git commit` and `git tag`.
pub(crate) fn backend_with_programs<T>(
    request_id: &str,
    programs: &Programs,
    handler: impl FnOnce(&gwz_core::git::Git2Backend, String) -> gwz_core::model::ModelResult<T>,
) -> PyResult<T> {
    handler(&programs.backend(), operation_id(request_id)).map_err(error::model)
}

pub(crate) fn backend<T>(
    request_id: &str,
    handler: impl FnOnce(&gwz_core::git::Git2Backend, String) -> gwz_core::model::ModelResult<T>,
) -> PyResult<T> {
    handler(&Programs::default().backend(), operation_id(request_id)).map_err(error::model)
}

/// Runs a handler that reports events on its operation's record: the one
/// `submit` began (`caller.submitted`), or for a plain call one begun here. A call
/// whose handler fails ends the record it began with that failure, so its
/// request ID is free again once the call returns.
pub(crate) fn backend_with_events<T>(
    request_id: &str,
    caller: &Caller<'_>,
    handler: impl FnOnce(
        &gwz_core::git::Git2Backend,
        String,
        &dyn gwz_core::operation::EventSink,
    ) -> gwz_core::model::ModelResult<T>,
) -> PyResult<(T, operations::OperationRecorder)> {
    let operation_id = operation_id(request_id);
    let recorder = match caller.submitted {
        Some(recorder) => recorder.clone(),
        None => operations::begin(&operation_id).map_err(error::model)?,
    };
    match handler(&caller.programs.backend(), operation_id, &recorder) {
        Ok(response) => Ok((response, recorder)),
        Err(failure) => {
            // A submitted operation's failure is recorded by its worker.
            if caller.submitted.is_none() {
                recorder.refuse(failure.clone());
            }
            Err(error::model(failure))
        }
    }
}

pub(crate) fn backend_with_recorder<T>(
    operation_id: &str,
    recorder: &operations::OperationRecorder,
    handler: impl FnOnce(
        &gwz_core::git::Git2Backend,
        String,
        &dyn gwz_core::operation::EventSink,
    ) -> gwz_core::model::ModelResult<T>,
) -> gwz_core::model::ModelResult<T> {
    handler(
        &Programs::default().backend(),
        operation_id.to_owned(),
        recorder,
    )
}
