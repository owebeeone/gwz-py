use pyo3::PyResult;

use crate::{error, operations};

pub(crate) fn operation_id(request_id: &str) -> String {
    format!("op_{request_id}")
}

pub(crate) fn no_backend<T>(
    request_id: &str,
    handler: impl FnOnce(String) -> gwz_core::model::ModelResult<T>,
) -> PyResult<T> {
    handler(operation_id(request_id)).map_err(error::model)
}

/// What a call needs whose `git` can be cancelled, and may ask something if there
/// is a terminal.
#[derive(Default)]
pub(crate) struct Programs {
    pub(crate) cancel: gwz_core::git::Cancel,
    pub(crate) terminal: Option<gwz_core::git::SharedTerminal>,
}

/// As [`backend`], for `git commit` and `git tag`.
pub(crate) fn backend_with_programs<T>(
    request_id: &str,
    programs: &Programs,
    handler: impl FnOnce(&gwz_core::git::Git2Backend, String) -> gwz_core::model::ModelResult<T>,
) -> PyResult<T> {
    let backend = gwz_core::git::Git2Backend::for_operation(
        programs.cancel.clone(),
        programs.terminal.clone(),
    );
    handler(&backend, operation_id(request_id)).map_err(error::model)
}

pub(crate) fn backend<T>(
    request_id: &str,
    handler: impl FnOnce(&gwz_core::git::Git2Backend, String) -> gwz_core::model::ModelResult<T>,
) -> PyResult<T> {
    let backend = gwz_core::git::Git2Backend::new();
    handler(&backend, operation_id(request_id)).map_err(error::model)
}

/// Runs a handler that reports events on its operation's record: the one
/// `submit` began (`submitted`), or for a plain call one begun here. A call
/// whose handler fails ends the record it began with that failure, so its
/// request ID is free again once the call returns.
pub(crate) fn backend_with_events<T>(
    request_id: &str,
    submitted: Option<&operations::OperationRecorder>,
    handler: impl FnOnce(
        &gwz_core::git::Git2Backend,
        String,
        &dyn gwz_core::operation::EventSink,
    ) -> gwz_core::model::ModelResult<T>,
) -> PyResult<(T, operations::OperationRecorder)> {
    let operation_id = operation_id(request_id);
    let recorder = match submitted {
        Some(recorder) => recorder.clone(),
        None => operations::begin(&operation_id).map_err(error::model)?,
    };
    match backend_with_recorder(&operation_id, &recorder, handler) {
        Ok(response) => Ok((response, recorder)),
        Err(failure) => {
            // A submitted operation's failure is recorded by its worker.
            if submitted.is_none() {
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
    let backend = gwz_core::git::Git2Backend::new();
    handler(&backend, operation_id.to_owned(), recorder)
}
