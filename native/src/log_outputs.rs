//! Reading the commit-log output spools of a client.

use pyo3::PyResult;

use gwz_core::operation::{CommitLogOutputRegistry, CommitLogReadRequest, CommitLogReadState};

use crate::{codec, error};

pub(crate) fn read(
    registry: &CommitLogOutputRegistry,
    log_id: &str,
    cursor: Option<u64>,
    max_records: Option<u32>,
) -> PyResult<(Vec<Vec<u8>>, u64, &'static str)> {
    let response = registry
        .read(
            log_id,
            &CommitLogReadRequest {
                cursor,
                max_records,
            },
        )
        .map_err(error::model)?;
    let records = response
        .records
        .into_iter()
        .map(|record| codec::encode_message("encode LogOutputRecord", || record.to_cbor()))
        .collect::<PyResult<Vec<_>>>()?;
    let state = match response.state {
        CommitLogReadState::Data => "data",
        CommitLogReadState::Eof => "eof",
    };
    Ok((records, response.next_cursor, state))
}
