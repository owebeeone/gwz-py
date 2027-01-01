//! The methods that reach remotes, whose core runs in this process or, if the user has
//! settled it so, in a child: this Python again, without the packages of the environment.

use std::ffi::OsString;
use std::path::PathBuf;

use gwz_core::git::{CoreProcess, core_process};
use gwz_core::model::{ErrorCode, ModelError, ModelResult};
use gwz_core::operation::{EventSink, NullSink};
use gwz_core::workspace_ops::{ChildCore, RemoteMethod, read_answer};
use gwz_core::{Cbor, ResponseEnvelope};
use pyo3::prelude::*;

use super::Caller;
use crate::{codec, error, shims};

/// Loads the module whose file is the first argument, and is its core. A Ctrl-C is for the
/// process that started this one.
const CORE: &str = "\
import signal, sys
signal.signal(signal.SIGINT, lambda *_: None)
from importlib.util import module_from_spec, spec_from_file_location
spec = spec_from_file_location('_gwz_core', sys.argv[1])
module = module_from_spec(spec)
spec.loader.exec_module(module)
module.serve_core(len(sys.argv) > 2)
";

pub(crate) fn call(
    method: &str,
    request_message: &str,
    response_message: &str,
    request_bytes: &[u8],
    caller: &Caller<'_>,
) -> PyResult<Vec<u8>> {
    // `pull_head` has the messages PullHeadRequest and PullHeadResponse.
    let name: String = method
        .split('_')
        .map(|word| word[..1].to_uppercase() + &word[1..])
        .collect();
    codec::require_request(method, request_message, &format!("{name}Request"))?;
    codec::require_response(method, response_message, &format!("{name}Response"))?;
    let request = RemoteMethod::from_message(method, request_bytes).map_err(|error| {
        error::protocol(format!("decode {name}Request failed: {}", error.message))
    })?;
    let operation_id = shims::operation_id(&request.meta().request_id);
    let recorder = match (caller.submitted, &request) {
        (Some(recorder), _) => Some(recorder.clone()),
        // It has no events, and its result is the response alone.
        (None, RemoteMethod::Tag(_)) => None,
        (None, _) => {
            let records = &caller.programs.owner.records;
            Some(records.begin(&operation_id).map_err(error::model)?)
        }
    };
    let events = recorder
        .as_ref()
        .map_or(&NullSink as &dyn EventSink, |own| own);
    let answer = run(request, caller.programs, &operation_id, events);
    let response = answer.and_then(|answer| read_answer(&answer, |response| Ok(response.clone())));
    match (response, recorder) {
        (Ok(response), Some(recorder)) => {
            recorder.finish(&envelope(&response)?)?;
            Ok(codec::encode_cbor(&response))
        }
        (Ok(response), None) => Ok(codec::encode_cbor(&response)),
        (Err(failure), recorder) => {
            // A submitted operation's failure is recorded by its worker.
            if let Some(recorder) = recorder.filter(|_| caller.submitted.is_none()) {
                recorder.refuse(failure.clone());
            }
            Err(error::model(failure))
        }
    }
}

/// Every response of these methods has it as its first field.
fn envelope(response: &Cbor) -> PyResult<ResponseEnvelope> {
    let envelope = response.try_get(1).and_then(ResponseEnvelope::from_cbor);
    envelope.map_err(|error| error::runtime(format!("a response has no envelope: {error:?}")))
}

fn run(
    method: RemoteMethod,
    programs: &shims::Programs,
    operation_id: &str,
    events: &dyn EventSink,
) -> ModelResult<Vec<u8>> {
    let remotes = programs.owner.remotes();
    let (backend, call) = (programs.backend_reaching(&remotes), programs.call());
    let invalid =
        |error: gwz_connect::Failure| ModelError::new(ErrorCode::InvalidRequest, error.to_string());
    let (process, hosts) = if method.reaches_remotes() {
        core_process(remotes.home.as_deref()).map_err(invalid)?
    } else {
        Default::default()
    };
    if process == CoreProcess::Inside {
        return Ok(method.run(&backend, &call, operation_id, events));
    }
    let (program, module) = Python::attach(python).map_err(|error| {
        let text = format!("no Python to run the core of gwz in: {error}");
        ModelError::new(ErrorCode::InternalError, text)
    })?;
    let mut arguments: Vec<OsString> = ["-I", "-S", "-c", CORE].map(Into::into).into();
    arguments.push(module.into());
    arguments.extend(programs.terminal.is_some().then(|| "terminal".into()));
    let core = ChildCore {
        program: &program,
        arguments: &arguments,
        version: gwz_core::version(),
        connector: remotes.connector,
        hosts,
    };
    let answer = core.run(&method, &backend, &call, operation_id, events);
    answer.map_err(|error| {
        if call.cancel().is_cancelled() {
            // libgit2 was at work in a folder, and the core ended with it.
            ModelError::new(ErrorCode::Cancelled, "the operation was cancelled")
        } else {
            error
        }
    })
}

/// The interpreter that runs this, not the launcher of an environment, and this module's file.
///
/// Where Python is built into a program, both names can be that program. Started again it would
/// do its own work, and perhaps come here and start itself once more.
fn python(py: Python<'_>) -> PyResult<(PathBuf, PathBuf)> {
    let sys = py.import("sys")?;
    let program = ["_base_executable", "executable"]
        .into_iter()
        .filter_map(|name| sys.getattr(name).ok()?.extract::<PathBuf>().ok())
        .find(|program| program.is_absolute())
        .ok_or_else(|| error::runtime("sys.executable does not name it"))?;
    let name = program.file_stem().unwrap_or_default();
    let name = name.to_string_lossy().to_lowercase();
    let known = ["python", "pypy", "graalpy"];
    if sys.hasattr("frozen")? || !known.iter().any(|known| name.starts_with(known)) {
        let text = format!(
            "{} is no Python interpreter; set core.process to inside in ~/.gwz.conf/config",
            program.display()
        );
        return Err(error::runtime(text));
    }
    let module = py.import("gwz._gwz_core")?.getattr("__file__")?.extract()?;
    Ok((program, module))
}
