use std::collections::{HashMap, VecDeque};
use std::sync::{Arc, Condvar, Mutex, PoisonError};
use std::thread;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use gwz_core::model::{ErrorCode, ModelError, ModelResult};
use pyo3::PyResult;

use crate::error;

/// The records of one client's operations: all that run, and the last that have ended.
#[derive(Default)]
pub(crate) struct OperationStore {
    /// How many that have ended are kept; all without a number.
    keep: Option<usize>,
    records: Mutex<Records>,
}

#[derive(Default)]
struct Records {
    by_id: HashMap<String, Arc<OperationRecord>>,
    /// Those of them that have ended, the oldest first.
    ended: VecDeque<(String, Arc<OperationRecord>)>,
}

impl OperationStore {
    pub(crate) fn new(keep: Option<usize>) -> Arc<Self> {
        Arc::new(Self {
            keep,
            ..Self::default()
        })
    }

    /// Begins the record of the operation ID that a request ID names. A request
    /// ID is unique among live operations: one that matches a live operation's is
    /// refused with `InvalidRequest` before any effect, and one that matches an
    /// ended operation's replaces the ended record with a fresh one.
    pub(crate) fn begin(self: &Arc<Self>, operation_id: &str) -> ModelResult<OperationRecorder> {
        let mut records = self.records.lock().expect("operation store poisoned");
        if let Some(before) = records.by_id.get(operation_id).cloned() {
            if before.is_live() {
                return Err(ModelError::new(
                    ErrorCode::InvalidRequest,
                    format!(
                        "operation {operation_id} is still running: a request_id must not match a live operation's"
                    ),
                ));
            }
            records
                .ended
                .retain(|(_, ended)| !Arc::ptr_eq(ended, &before));
        }
        let record = Arc::new(OperationRecord::new());
        let added = Arc::clone(&record);
        records.by_id.insert(operation_id.to_owned(), added);
        Ok(OperationRecorder::new(operation_id, record, self))
    }

    /// Forgets the oldest if there are too many. It runs from a drop, and so takes a
    /// poisoned lock.
    fn has_ended(&self, operation_id: &str, record: &Arc<OperationRecord>) {
        let mut records = self.records.lock().unwrap_or_else(PoisonError::into_inner);
        // Another may have begun with its ID since it had its outcome.
        let its_own = records.by_id.get(operation_id);
        if !its_own.is_some_and(|found| Arc::ptr_eq(found, record)) {
            return;
        }
        let ended = (operation_id.to_owned(), Arc::clone(record));
        records.ended.push_back(ended);
        while self.keep.is_some_and(|keep| records.ended.len() > keep) {
            if let Some((oldest, _)) = records.ended.pop_front() {
                records.by_id.remove(&oldest);
            }
        }
    }

    fn record(&self, operation_id: &str) -> PyResult<Arc<OperationRecord>> {
        self.records
            .lock()
            .expect("operation store poisoned")
            .by_id
            .get(operation_id)
            .cloned()
            .ok_or_else(|| {
                let kept = self.keep.map_or_else(String::new, |keep| {
                    format!(" (of those that have ended, the last {keep} are kept)")
                });
                error::runtime(format!("operation {operation_id} not found{kept}"))
            })
    }

    pub(crate) fn events(&self, operation_id: &str) -> PyResult<Vec<gwz_core::OperationEvent>> {
        Ok(self.record(operation_id)?.events())
    }

    pub(crate) fn wait_events(
        &self,
        operation_id: &str,
        after_sequence: i64,
        timeout: Duration,
    ) -> PyResult<(Vec<gwz_core::OperationEvent>, bool)> {
        Ok(self
            .record(operation_id)?
            .wait_events(after_sequence, timeout))
    }

    pub(crate) fn result(&self, operation_id: &str) -> PyResult<gwz_core::OperationResult> {
        self.record(operation_id)?.result()
    }

    pub(crate) fn try_result(
        &self,
        operation_id: &str,
    ) -> PyResult<Option<gwz_core::OperationResult>> {
        self.record(operation_id)?
            .try_result()
            .map_err(error::model)
    }

    pub(crate) fn merge_response(&self, operation_id: &str) -> PyResult<gwz_core::MergeResponse> {
        self.record(operation_id)?.merge_response(operation_id)
    }
}

struct OperationRecord {
    state: Mutex<OperationState>,
    changed: Condvar,
    started_at_ms: i64,
}

#[derive(Default)]
struct OperationState {
    events: Vec<gwz_core::OperationEvent>,
    result: Option<gwz_core::OperationResult>,
    merge_response: Option<gwz_core::MergeResponse>,
    /// Why the operation ended without a result.
    refusal: Option<ModelError>,
}

impl OperationState {
    fn ended(&self) -> bool {
        self.result.is_some() || self.refusal.is_some()
    }
}

impl OperationRecord {
    fn new() -> Self {
        Self {
            state: Mutex::new(OperationState::default()),
            changed: Condvar::new(),
            started_at_ms: now_ms(),
        }
    }

    /// Ends the record without a result: its readers get `reason` and its
    /// request ID is free again. A record that has ended is left as it is. It
    /// runs from a drop too, so it takes a poisoned lock rather than panic.
    fn refuse(&self, reason: ModelError) {
        let mut state = self.state.lock().unwrap_or_else(PoisonError::into_inner);
        if !state.ended() {
            state.refusal = Some(reason);
            drop(state);
            self.changed.notify_all();
        }
    }

    fn is_live(&self) -> bool {
        !self.state.lock().expect("operation state poisoned").ended()
    }

    fn push(&self, event: gwz_core::OperationEvent) {
        self.state
            .lock()
            .expect("operation state poisoned")
            .events
            .push(event);
        self.changed.notify_all();
    }

    fn events(&self) -> Vec<gwz_core::OperationEvent> {
        self.state
            .lock()
            .expect("operation state poisoned")
            .events
            .clone()
    }

    fn wait_events(
        &self,
        after_sequence: i64,
        timeout: Duration,
    ) -> (Vec<gwz_core::OperationEvent>, bool) {
        let mut state = self.state.lock().expect("operation state poisoned");
        loop {
            let events = unseen_events(&state.events, after_sequence);
            let complete = state.ended();
            if !events.is_empty() || complete {
                return (events, complete);
            }

            let wait = self
                .changed
                .wait_timeout(state, timeout)
                .expect("operation state poisoned");
            state = wait.0;
            if wait.1.timed_out() {
                return (unseen_events(&state.events, after_sequence), state.ended());
            }
        }
    }

    fn finish(&self, envelope: &gwz_core::ResponseEnvelope) -> PyResult<()> {
        let operation_id = envelope
            .meta
            .operation_id
            .clone()
            .ok_or_else(|| error::runtime("response is missing operation_id"))?;
        let result = gwz_core::OperationResult {
            transport: envelope.meta.transport.clone(),
            operation_id,
            request_id: envelope.meta.request_id.clone(),
            action: envelope.meta.action,
            aggregate_status: envelope.meta.aggregate_status,
            started_at_ms: self.started_at_ms,
            finished_at_ms: now_ms(),
            members: envelope.members.clone(),
            errors: envelope.errors.clone(),
            attribution: envelope.meta.attribution.clone(),
        };
        self.complete(result, None)
    }

    fn finish_error(
        &self,
        operation_id: String,
        request_id: String,
        _schema_version: String,
        action: gwz_core::ActionKind,
        error: gwz_core::GwzError,
    ) -> PyResult<()> {
        self.complete(
            gwz_core::OperationResult {
                transport: None,
                operation_id,
                request_id,
                action,
                aggregate_status: gwz_core::AggregateStatus::Failed,
                started_at_ms: self.started_at_ms,
                finished_at_ms: now_ms(),
                members: Vec::new(),
                errors: vec![error],
                attribution: None,
            },
            None,
        )
    }

    fn finish_model_error(
        &self,
        operation_id: String,
        meta: &gwz_core::RequestMeta,
        action: gwz_core::ActionKind,
        error: &gwz_core::model::ModelError,
    ) -> PyResult<()> {
        self.complete(
            gwz_core::OperationResult {
                transport: error
                    .response_meta
                    .as_ref()
                    .and_then(|meta| meta.transport.clone()),
                operation_id,
                request_id: meta.request_id.clone(),
                action,
                aggregate_status: gwz_core::AggregateStatus::Failed,
                started_at_ms: self.started_at_ms,
                finished_at_ms: now_ms(),
                members: Vec::new(),
                errors: vec![error.into()],
                attribution: meta.attribution.clone(),
            },
            None,
        )
    }

    fn finish_merge(&self, response: &gwz_core::MergeResponse) -> PyResult<()> {
        let envelope = &response.response;
        let operation_id = envelope
            .meta
            .operation_id
            .clone()
            .ok_or_else(|| error::runtime("response is missing operation_id"))?;
        let result = gwz_core::OperationResult {
            transport: envelope.meta.transport.clone(),
            operation_id,
            request_id: envelope.meta.request_id.clone(),
            action: envelope.meta.action,
            aggregate_status: envelope.meta.aggregate_status,
            started_at_ms: self.started_at_ms,
            finished_at_ms: now_ms(),
            members: envelope.members.clone(),
            errors: envelope.errors.clone(),
            attribution: envelope.meta.attribution.clone(),
        };
        self.complete(result, Some(response.clone()))
    }

    fn complete(
        &self,
        result: gwz_core::OperationResult,
        merge_response: Option<gwz_core::MergeResponse>,
    ) -> PyResult<()> {
        let mut state = self.state.lock().expect("operation state poisoned");
        if state.ended() {
            return Err(error::runtime(format!(
                "operation {} is already complete",
                result.operation_id
            )));
        }

        // Publish the typed response and terminal result under the same lock.
        // Readers can therefore never observe completion without also seeing
        // the successful merge response.
        state.merge_response = merge_response;
        state.result = Some(result);
        drop(state);
        self.changed.notify_all();
        Ok(())
    }

    fn try_result(&self) -> Result<Option<gwz_core::OperationResult>, ModelError> {
        let state = self.state.lock().expect("operation state poisoned");
        match &state.refusal {
            Some(reason) => Err(reason.clone()),
            None => Ok(state.result.clone()),
        }
    }

    // `error::model` needs the Python interpreter, whose holder may be waiting
    // for this record's lock: the lock is released before building the error.
    fn result(&self) -> PyResult<gwz_core::OperationResult> {
        let mut state = self.state.lock().expect("operation state poisoned");
        loop {
            if let Some(value) = &state.result {
                return Ok(value.clone());
            }
            if let Some(reason) = state.refusal.clone() {
                drop(state);
                return Err(error::model(reason));
            }
            state = self.changed.wait(state).expect("operation state poisoned");
        }
    }

    fn merge_response(&self, operation_id: &str) -> PyResult<gwz_core::MergeResponse> {
        let mut state = self.state.lock().expect("operation state poisoned");
        loop {
            if let Some(value) = &state.merge_response {
                return Ok(value.clone());
            }
            if let Some(reason) = state.refusal.clone() {
                drop(state);
                return Err(error::model(reason));
            }
            if state.result.is_some() {
                return Err(error::runtime(format!(
                    "operation {operation_id} completed without a successful merge response"
                )));
            }
            state = self.changed.wait(state).expect("operation state poisoned");
        }
    }
}

fn unseen_events(
    events: &[gwz_core::OperationEvent],
    after_sequence: i64,
) -> Vec<gwz_core::OperationEvent> {
    events
        .iter()
        .filter(|event| event.sequence >= after_sequence)
        .cloned()
        .collect()
}

/// What an operation records its events and outcome through. Its clones share
/// one writer: when the last is dropped the operation is over, and a record it
/// left without an outcome ends with an internal error.
#[derive(Clone)]
pub(crate) struct OperationRecorder {
    operation_id: String,
    record: Arc<OperationRecord>,
    _writer: Arc<Writer>,
}

struct Writer {
    operation_id: String,
    record: Arc<OperationRecord>,
    store: Arc<OperationStore>,
}

impl Drop for Writer {
    fn drop(&mut self) {
        self.record.refuse(ModelError::new(
            ErrorCode::InternalError,
            "the operation ended without recording its outcome",
        ));
        self.store.has_ended(&self.operation_id, &self.record);
    }
}

impl OperationRecorder {
    fn new(operation_id: &str, record: Arc<OperationRecord>, store: &Arc<OperationStore>) -> Self {
        Self {
            operation_id: operation_id.to_owned(),
            _writer: Arc::new(Writer {
                operation_id: operation_id.to_owned(),
                record: Arc::clone(&record),
                store: Arc::clone(store),
            }),
            record,
        }
    }

    pub(crate) fn refuse(&self, reason: ModelError) {
        self.record.refuse(reason);
    }

    pub(crate) fn finish(&self, envelope: &gwz_core::ResponseEnvelope) -> PyResult<()> {
        self.record.finish(envelope)
    }

    pub(crate) fn finish_error(
        &self,
        request_id: String,
        schema_version: String,
        action: gwz_core::ActionKind,
        error: gwz_core::GwzError,
    ) -> PyResult<()> {
        self.record.finish_error(
            self.operation_id.clone(),
            request_id,
            schema_version,
            action,
            error,
        )
    }

    pub(crate) fn finish_model_error(
        &self,
        meta: &gwz_core::RequestMeta,
        action: gwz_core::ActionKind,
        error: &gwz_core::model::ModelError,
    ) -> PyResult<()> {
        self.record
            .finish_model_error(self.operation_id.clone(), meta, action, error)
    }

    pub(crate) fn finish_merge(&self, response: &gwz_core::MergeResponse) -> PyResult<()> {
        if response.response.meta.operation_id.as_deref() != Some(self.operation_id.as_str()) {
            return Err(error::runtime(format!(
                "merge response operation_id does not match {}",
                self.operation_id
            )));
        }
        self.record.finish_merge(response)
    }
}

impl gwz_core::operation::EventSink for OperationRecorder {
    fn deliver(&self, mut event: gwz_core::OperationEvent) {
        if event.operation_id.is_empty() {
            event.operation_id = self.operation_id.clone();
        }
        let delay = test_event_delay(&event);
        self.record.push(event);
        if let Some(delay) = delay {
            thread::sleep(delay);
        }
    }
}

fn test_event_delay(event: &gwz_core::OperationEvent) -> Option<Duration> {
    if event.kind != gwz_core::EventKind::OperationStarted {
        return None;
    }
    let ms = std::env::var("GWZ_PY_TEST_EVENT_DELAY_MS")
        .ok()?
        .parse()
        .ok()?;
    Some(Duration::from_millis(ms))
}

fn now_ms() -> i64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_millis()
        .try_into()
        .unwrap_or(i64::MAX)
}

#[cfg(test)]
mod tests {
    use std::sync::{Arc, mpsc};
    use std::thread;

    use super::*;

    fn request_meta(request_id: &str) -> gwz_core::RequestMeta {
        gwz_core::RequestMeta {
            request_id: request_id.to_owned(),
            schema_version: "gwz.protocol/v0".to_owned(),
            ..gwz_core::RequestMeta::default()
        }
    }

    fn merge_response(request_id: &str) -> gwz_core::MergeResponse {
        gwz_core::MergeResponse {
            response: gwz_core::ResponseEnvelope {
                meta: gwz_core::ResponseMeta {
                    transport: None,
                    request_id: request_id.to_owned(),
                    schema_version: "gwz.protocol/v0".to_owned(),
                    action: gwz_core::ActionKind::Merge,
                    aggregate_status: gwz_core::AggregateStatus::Ok,
                    operation_id: Some("op_test".to_owned()),
                    message: None,
                    attribution: None,
                },
                members: Vec::new(),
                errors: Vec::new(),
            },
            state: gwz_core::MergeOperationState::Idle,
            ..gwz_core::MergeResponse::default()
        }
    }

    fn finish_failed(recorder: &OperationRecorder, message: &str) {
        recorder
            .finish_error(
                "req".into(),
                "gwz.protocol/v0".into(),
                gwz_core::ActionKind::Fetch,
                gwz_core::GwzError {
                    message: message.into(),
                    ..Default::default()
                },
            )
            .unwrap();
    }

    #[test]
    fn a_live_request_id_is_refused_and_an_ended_one_begins_afresh() {
        let store = OperationStore::new(None);
        let first = store.begin("op_req").unwrap();
        let refused = store.begin("op_req").err().expect("a live ID is refused");
        assert_eq!(refused.code, ErrorCode::InvalidRequest);
        finish_failed(&first, "first");

        let second = store.begin("op_req").expect("an ended ID begins afresh");
        assert!(store.try_result("op_req").unwrap().is_none());
        finish_failed(&second, "second");
        assert_eq!(store.result("op_req").unwrap().errors[0].message, "second");
        assert_eq!(first.record.result().unwrap().errors[0].message, "first");
    }

    #[test]
    fn the_last_that_ended_are_kept_and_all_that_run() {
        let store = OperationStore::new(Some(100));
        let running = store.begin("op_running").unwrap();
        for number in 0..1000 {
            // Every second one is the same.
            let id = match number % 2 {
                0 => "op_same".to_owned(),
                _ => format!("op_{number}"),
            };
            finish_failed(&store.begin(&id).unwrap(), &number.to_string());
        }
        let records = store.records.lock().unwrap();
        assert_eq!((records.by_id.len(), records.ended.len()), (101, 100));
        drop(records);
        let message = |id| store.result(id).unwrap().errors[0].message.clone();
        assert_eq!(
            (message("op_same"), message("op_803")),
            ("998".into(), "803".into())
        );
        assert!(store.events("op_running").is_ok());
        drop(running);

        let none = OperationStore::new(Some(0));
        let recorder = none.begin("op_none").unwrap();
        finish_failed(&recorder, "none");
        drop(recorder);
        assert!(none.records.lock().unwrap().by_id.is_empty());
    }

    #[test]
    fn a_record_left_without_an_outcome_ends_with_its_last_recorder() {
        let store = OperationStore::new(None);
        let recorder = store.begin("op_left").unwrap();
        let copy = recorder.clone();
        drop(recorder);
        assert!(!store.wait_events("op_left", 0, Duration::ZERO).unwrap().1);
        let record = Arc::clone(&copy.record);
        drop(copy);
        assert!(store.wait_events("op_left", 0, Duration::ZERO).unwrap().1);
        let reason = record.try_result().expect_err("the record is refused");
        assert_eq!(reason.code, ErrorCode::InternalError);
        store
            .begin("op_left")
            .expect("its request ID is free again");
    }

    #[test]
    fn duplicate_completion_preserves_the_first_result_and_response() {
        let record = OperationRecord::new();
        let first = merge_response("req_first");
        let second = merge_response("req_second");

        record.finish_merge(&first).unwrap();
        assert!(record.finish_merge(&second).is_err());

        assert_eq!(record.result().unwrap().request_id, "req_first");
        assert_eq!(record.merge_response("op_test").unwrap(), first);
    }

    #[test]
    fn model_failure_retains_structured_member_error_and_completes() {
        let record = OperationRecord::new();
        let model_error = gwz_core::model::ModelError::new(
            gwz_core::model::ErrorCode::GitCommandFailed,
            "source ref was not found",
        )
        .with_member("mem_app", "repos/app");

        record
            .finish_model_error(
                "op_test".to_owned(),
                &request_meta("req_failed"),
                gwz_core::ActionKind::Merge,
                &model_error,
            )
            .unwrap();

        let result = record.result().unwrap();
        assert_eq!(result.aggregate_status, gwz_core::AggregateStatus::Failed);
        assert_eq!(result.errors.len(), 1);
        assert_eq!(
            result.errors[0].code,
            gwz_core::GwzErrorCode::GitCommandFailed
        );
        assert_eq!(result.errors[0].member_id.as_deref(), Some("mem_app"));
        assert_eq!(result.errors[0].member_path.as_deref(), Some("repos/app"));
        assert_eq!(
            result.errors[0].target_kind,
            Some(gwz_core::TargetKind::Member)
        );
        assert!(record.merge_response("op_test").is_err());
    }

    #[test]
    fn completion_wakes_all_readers_with_response_already_visible() {
        let record = Arc::new(OperationRecord::new());
        let (sender, receiver) = mpsc::channel();

        for _ in 0..2 {
            let record = Arc::clone(&record);
            let sender = sender.clone();
            thread::spawn(move || {
                sender.send(record.result().unwrap().request_id).unwrap();
            });
        }
        for _ in 0..2 {
            let record = Arc::clone(&record);
            let sender = sender.clone();
            thread::spawn(move || {
                let response = record.merge_response("op_test").unwrap();
                sender.send(response.response.meta.request_id).unwrap();
            });
        }
        {
            let record = Arc::clone(&record);
            let sender = sender.clone();
            thread::spawn(move || {
                let (_, complete) = record.wait_events(0, Duration::from_secs(5));
                assert!(complete);
                let response = record.merge_response("op_test").unwrap();
                sender.send(response.response.meta.request_id).unwrap();
            });
        }
        drop(sender);

        record.finish_merge(&merge_response("req_success")).unwrap();

        for _ in 0..5 {
            assert_eq!(
                receiver.recv_timeout(Duration::from_secs(2)).unwrap(),
                "req_success"
            );
        }
    }

    #[test]
    fn failure_finish_event_precedes_completion_and_wakes_all_waiters() {
        let record = Arc::new(OperationRecord::new());
        let (sender, receiver) = mpsc::channel();
        record.push(gwz_core::OperationEvent {
            operation_id: "op_test".to_owned(),
            request_id: "req_failed".to_owned(),
            sequence: 0,
            kind: gwz_core::EventKind::OperationStarted,
            ..gwz_core::OperationEvent::default()
        });

        for _ in 0..2 {
            let record = Arc::clone(&record);
            let sender = sender.clone();
            thread::spawn(move || {
                let result = record.result().unwrap();
                sender
                    .send(format!("result:{:?}", result.errors[0].code))
                    .unwrap();
            });
        }
        for _ in 0..2 {
            let record = Arc::clone(&record);
            let sender = sender.clone();
            thread::spawn(move || {
                let mut kinds = Vec::new();
                let mut next_sequence = 0;
                loop {
                    let (events, complete) =
                        record.wait_events(next_sequence, Duration::from_secs(5));
                    if let Some(last) = events.last() {
                        next_sequence = last.sequence + 1;
                    }
                    kinds.extend(events.into_iter().map(|event| event.kind));
                    if complete {
                        sender.send(format!("events:{kinds:?}")).unwrap();
                        break;
                    }
                }
            });
        }
        drop(sender);

        record.push(gwz_core::OperationEvent {
            operation_id: "op_test".to_owned(),
            request_id: "req_failed".to_owned(),
            sequence: 1,
            kind: gwz_core::EventKind::OperationFinished,
            ..gwz_core::OperationEvent::default()
        });
        assert!(
            record.try_result().unwrap().is_none(),
            "the finish event must be stored before completion is published"
        );
        record
            .finish_model_error(
                "op_test".to_owned(),
                &request_meta("req_failed"),
                gwz_core::ActionKind::Merge,
                &gwz_core::model::ModelError::new(
                    gwz_core::model::ErrorCode::InvalidRequest,
                    "invalid attribution",
                ),
            )
            .unwrap();

        let messages = (0..4)
            .map(|_| receiver.recv_timeout(Duration::from_secs(2)).unwrap())
            .collect::<Vec<_>>();
        assert_eq!(
            messages
                .iter()
                .filter(|message| *message == "result:InvalidRequest")
                .count(),
            2
        );
        assert_eq!(
            messages
                .iter()
                .filter(|message| { *message == "events:[OperationStarted, OperationFinished]" })
                .count(),
            2
        );
    }
}
