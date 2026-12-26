use pyo3::exceptions::{PyRuntimeError, PyValueError};
use pyo3::types::{PyAnyMethods, PyDict};
use pyo3::{PyErr, PyResult, Python};

pub(crate) fn protocol(message: impl Into<String>) -> PyErr {
    PyValueError::new_err(message.into())
}

pub(crate) fn runtime(message: impl Into<String>) -> PyErr {
    PyRuntimeError::new_err(message.into())
}

pub(crate) fn model(error: gwz_core::model::ModelError) -> PyErr {
    let response_meta = error
        .response_meta
        .as_ref()
        .map(|meta| gwz_core::encode(&meta.to_cbor()));
    let display = error.to_string();
    let record = gwz_core::encode(&gwz_core::GwzError::from(&error).to_cbor());
    let code = format!("{:?}", error.code);
    let member_id = error.member_id;
    let member_path = error.member_path;
    let record_context = error.record_context.map(|context| {
        let context = *context;
        (
            context.merge_id,
            context.schema,
            context.record_schema_version,
            context.required_wave.map(|wave| format!("{wave:?}")),
            context.legacy_mode,
        )
    });
    let target_kind =
        if member_id.as_deref() == Some("@root") && member_path.as_deref() == Some(".") {
            Some("Root".to_owned())
        } else {
            (member_id.is_some() || member_path.is_some()).then(|| "Member".to_owned())
        };
    let machine_message = error.message;
    let exception = PyRuntimeError::new_err(display.clone());
    let attached = Python::attach(|py| -> PyResult<()> {
        let value = exception.value(py);
        value.setattr("error_cbor", pyo3::types::PyBytes::new(py, &record))?;
        value.setattr("code", code)?;
        value.setattr("member_id", member_id)?;
        value.setattr("member_path", member_path)?;
        value.setattr("target_kind", target_kind)?;
        value.setattr("detail", None::<String>)?;
        value.setattr("machine_message", machine_message)?;
        if let Some(bytes) = response_meta {
            value.setattr("response_meta_cbor", pyo3::types::PyBytes::new(py, &bytes))?;
        }
        if let Some((merge_id, schema, version, required_wave, legacy_mode)) = record_context {
            let context = PyDict::new(py);
            context.set_item("merge_id", merge_id)?;
            context.set_item("schema", schema)?;
            context.set_item("record_schema_version", version)?;
            context.set_item("required_wave", required_wave)?;
            context.set_item("legacy_mode", legacy_mode)?;
            value.setattr("record_context", context)?;
        } else {
            value.setattr("record_context", None::<String>)?;
        }
        Ok(())
    });
    if attached.is_err() {
        return PyRuntimeError::new_err(display);
    }
    exception
}

/// The error of the protocol that stands for `exception`: the one that [`model`]
/// was given, or `InternalError` for any other.
pub(crate) fn record(exception: &PyErr) -> gwz_core::GwzError {
    let attached = Python::attach(|py| -> PyResult<Vec<u8>> {
        exception.value(py).getattr("error_cbor")?.extract()
    });
    attached
        .and_then(|bytes| {
            crate::codec::decode_message(&bytes, "decode error", gwz_core::GwzError::from_cbor)
        })
        .unwrap_or_else(|_| gwz_core::GwzError {
            code: gwz_core::GwzErrorCode::InternalError,
            message: exception.to_string(),
            member_id: None,
            member_path: None,
            detail: None,
            target_kind: None,
            record_context: None,
        })
}

pub(crate) fn unsupported_method(method: &str) -> PyErr {
    protocol(format!("unsupported gwz-core method: {method}"))
}

pub(crate) fn unsupported<T>(method: &str) -> PyResult<T> {
    Err(unsupported_method(method))
}
