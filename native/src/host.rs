//! What one client owns: its connections, its running work, its records and its outputs.

use std::collections::{HashMap, VecDeque};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::{self, RecvTimeoutError, Sender};
use std::sync::{Arc, Condvar, Mutex, MutexGuard, PoisonError, Weak};
use std::thread;
use std::time::{Duration, Instant};

use gwz_connect::{CallContext, Choice, Connector, Exchange, Failure, Service, Several, Shape};
use gwz_core::git::Cancel;
use gwz_core::model::{ErrorCode, ModelError, ModelResult};
use gwz_core::{diff::DiffLogRegistry, operation::CommitLogOutputRegistry};
use gwz_git_url::Address;
use gwz_http::Http;
use gwz_ssh::Ssh;
use pyo3::{PyResult, Python};

use crate::error;
use crate::operations::OperationStore;
use crate::shims::{self, Remotes};

/// How long connections are kept at most. What a connector reads only once, such as the
/// trusted certificates, is as old as this at most.
const FRESH: Duration = Duration::from_secs(600);

/// How long connections are kept after the last operation that used one.
const IDLE: Duration = Duration::from_secs(60);

pub(crate) struct Owner {
    pub(crate) records: Arc<OperationStore>,
    pub(crate) diffs: DiffLogRegistry,
    pub(crate) logs: CommitLogOutputRegistry,
    /// How many outputs of each of these two are kept; all without a number.
    keep: Option<usize>,
    made_diffs: Made,
    made_logs: Made,
    /// Whether an operation may use the connections of an earlier one.
    keeps_connections: bool,
    idle: Duration,
    connectors: Mutex<Option<Connectors>>,
    running: Mutex<Running>,
    ended: Condvar,
}

#[derive(Default)]
struct Running {
    closed: bool,
    /// Python ends: nothing may leave it any more.
    ending: bool,
    /// How many threads of Python are in the host and not back in Python yet. Those that
    /// wait in `close` and `rests` are counted apart, as they wait for the others.
    away: usize,
    away_waiting: usize,
    begun: u64,
    /// What ends each call and each submitted operation, by the number it began with.
    cancels: HashMap<u64, Cancel>,
}

/// The IDs of outputs, the oldest first.
#[derive(Default)]
struct Made(Mutex<VecDeque<String>>);

impl Made {
    /// Adds `id`, and returns what is too much then.
    fn add(&self, id: &str, keep: usize) -> Vec<String> {
        let mut made = self.0.lock().unwrap_or_else(PoisonError::into_inner);
        made.push_back(id.to_owned());
        let many = made.len().saturating_sub(keep);
        made.drain(..many).collect()
    }
}

/// What operations share, as long as their settings are the same.
struct Connectors {
    /// Tells the thread that waits to close them, by its end, that they are gone.
    _held: Option<Sender<()>>,
    made: Instant,
    settings: (gwz_http::Settings, Option<gwz_ssh::Settings>),
    http: Http,
    ssh: Option<Ssh>,
    used: Arc<Used>,
}

/// When an operation that has reached a server let go of the connectors. As many others
/// own this as there are operations that have them.
struct Used(Mutex<Instant>);

/// The connectors, for one operation.
struct Lent {
    connectors: Several,
    reached: AtomicBool,
    used: Arc<Used>,
}

impl Connector for Lent {
    fn shape(&self, address: &Address) -> Option<Shape> {
        self.connectors.shape(address)
    }

    fn open(
        &self,
        context: &CallContext,
        address: &Address,
        service: Service,
        choice: &Choice,
    ) -> Result<Box<dyn Exchange>, Failure> {
        self.reached.store(true, Ordering::Relaxed);
        self.connectors.open(context, address, service, choice)
    }
}

impl Drop for Lent {
    fn drop(&mut self) {
        if *self.reached.get_mut() {
            *self.used.0.lock().unwrap_or_else(PoisonError::into_inner) = Instant::now();
        }
    }
}

impl Connectors {
    fn new(settings: (gwz_http::Settings, Option<gwz_ssh::Settings>)) -> Self {
        let (http, ssh) = settings.clone();
        let home = ssh.as_ref().map(|ssh| ssh.home.clone());
        let http = Http::new(http).warning(shims::warn);
        Self {
            _held: None,
            made: Instant::now(),
            settings,
            http: http.ruled_by(move || gwz_core::git::sign_in_rules(home.as_deref())),
            ssh: ssh.map(Ssh::new),
            used: Arc::new(Used(Mutex::new(Instant::now()))),
        }
    }

    /// For how long no operation has used them.
    fn rested(&self) -> Duration {
        let used = self.used.0.lock().unwrap_or_else(PoisonError::into_inner);
        match Arc::strong_count(&self.used) {
            1 => used.elapsed(),
            _ => Duration::ZERO,
        }
    }

    fn for_operation(&self) -> Remotes {
        let mut connectors: Vec<Arc<dyn Connector>> = vec![Arc::new(self.http.for_operation())];
        if let Some(ssh) = &self.ssh {
            connectors.push(Arc::new(ssh.for_operation()));
        }
        Remotes {
            connector: Arc::new(Lent {
                connectors: Several(connectors),
                reached: AtomicBool::new(false),
                used: Arc::clone(&self.used),
            }),
            home: self.settings.1.as_ref().map(|ssh| ssh.home.clone()),
        }
    }
}

impl Owner {
    pub(crate) fn new(keep_operations: Option<usize>, keeps_connections: bool) -> Arc<Self> {
        Self::with_idle(keep_operations, keeps_connections, IDLE)
    }

    fn with_idle(keep: Option<usize>, keeps_connections: bool, idle: Duration) -> Arc<Self> {
        Arc::new(Self {
            records: OperationStore::new(keep),
            diffs: DiffLogRegistry::new(),
            logs: CommitLogOutputRegistry::new(),
            keep,
            made_diffs: Made::default(),
            made_logs: Made::default(),
            keeps_connections,
            idle,
            connectors: Mutex::default(),
            running: Mutex::default(),
            ended: Condvar::new(),
        })
    }

    /// There is a new output of `diff`. Forgets the oldest if there are too many.
    pub(crate) fn made_diff(&self, id: &str) {
        if let Some(keep) = self.keep {
            for old in self.made_diffs.add(id, keep) {
                self.diffs.release(&old);
            }
        }
    }

    /// The same for `log`.
    pub(crate) fn made_log(&self, id: &str) {
        if let Some(keep) = self.keep {
            for old in self.made_logs.add(id, keep) {
                self.logs.release(&old);
            }
        }
    }

    /// Takes on a call or a submitted operation, which `cancel` ends.
    pub(crate) fn begin(self: &Arc<Self>, cancel: Cancel) -> ModelResult<Work> {
        let mut running = self.running();
        if running.closed {
            let text = "the client is closed";
            return Err(ModelError::new(ErrorCode::InvalidRequest, text));
        }
        running.begun += 1;
        let number = running.begun;
        running.cancels.insert(number, cancel.clone());
        Ok(Work {
            owner: Arc::clone(self),
            number,
            cancel,
        })
    }

    /// Takes nothing more on, cancels what runs, and waits for its end, for `most` if
    /// that is given. Returns whether all has ended. The connections go with the last
    /// operation that uses them.
    pub(crate) fn close(&self, most: Option<Duration>) -> bool {
        let began = Instant::now();
        let mut running = self.running();
        running.closed = true;
        let cancels: Vec<Cancel> = running.cancels.values().cloned().collect();
        drop(running);
        for cancel in cancels {
            cancel.cancel();
        }
        let connectors = self.connectors().take();
        drop(connectors);
        self.rests(most.map(|most| most.saturating_sub(began.elapsed())))
    }

    /// Waits until nothing runs, for `most` if that is given. Returns whether it is so.
    fn rests(&self, most: Option<Duration>) -> bool {
        self.waits(most, |running| running.cancels.is_empty()).1
    }

    /// As `rests`, and until every thread is back in Python that is not in `close` or here.
    pub(crate) fn rests_and_all_are_back(&self, most: Option<Duration>) -> bool {
        let rests = |running: &Running| running.cancels.is_empty() && running.away == 0;
        self.waits(most, rests).1
    }

    /// For the end of Python: `close`, and then no thread is away any more, nor goes.
    /// Returns whether it is so.
    ///
    /// Python 3.10 and 3.11 end a thread that comes back later where it stands. On Linux
    /// that unwinds it, through functions of Rust, and the process ends with SIGABRT.
    pub(crate) fn end(&self, most: Duration) -> bool {
        let began = Instant::now();
        if !self.close(Some(most)) {
            return false;
        }
        let left = most.saturating_sub(began.elapsed());
        let (mut running, back) = self.waits(Some(left), |running| {
            running.cancels.is_empty() && running.away == 0 && running.away_waiting == 0
        });
        running.ending |= back;
        back
    }

    fn waits(
        &self,
        most: Option<Duration>,
        good: impl Fn(&Running) -> bool,
    ) -> (MutexGuard<'_, Running>, bool) {
        let began = Instant::now();
        let mut running = self.running();
        while !good(&running) {
            let left = most.map(|most| most.saturating_sub(began.elapsed()));
            if left == Some(Duration::ZERO) {
                return (running, false);
            }
            let left = left.unwrap_or(Duration::MAX);
            let woken = self.ended.wait_timeout(running, left);
            running = woken.unwrap_or_else(PoisonError::into_inner).0;
        }
        (running, true)
    }

    /// Does `work` while other threads may use Python. Every function of the host that lets
    /// go of Python does it here, so that `end` can wait for its return.
    pub(crate) fn away<T: Send>(
        &self,
        py: Python<'_>,
        work: impl FnOnce() -> PyResult<T> + Send,
    ) -> PyResult<T> {
        let _away = self.leaves(|running| &mut running.away)?;
        py.detach(work)
    }

    /// The same for what waits for the others.
    pub(crate) fn away_waiting(&self, py: Python<'_>, wait: impl FnOnce() -> bool + Send) -> bool {
        match self.leaves(|running| &mut running.away_waiting) {
            Ok(_away) => py.detach(wait),
            // There is nothing left to wait for.
            Err(_) => true,
        }
    }

    fn leaves(&self, count: fn(&mut Running) -> &mut usize) -> PyResult<Away<'_>> {
        let mut running = self.running();
        if running.ending {
            return Err(error::runtime("Python ends"));
        }
        *count(&mut running) += 1;
        Ok(Away { owner: self, count })
    }

    /// What reaches remotes, for one operation. It reads the environment anew.
    pub(crate) fn remotes(self: &Arc<Self>) -> Remotes {
        let silence = gwz_core::git::server_silence();
        let settings = (
            gwz_http::Settings::from_environment(silence, env!("CARGO_PKG_VERSION")),
            gwz_ssh::Settings::from_environment(silence),
        );
        let mut kept = self.connectors();
        // `close` takes them after it has said so.
        if !self.keeps_connections || self.running().closed {
            drop(kept);
            return Connectors::new(settings).for_operation();
        }
        let good = |kept: &Connectors| kept.settings == settings && kept.made.elapsed() < FRESH;
        let old = kept.take_if(|kept| !good(kept));
        let remotes = kept
            .get_or_insert_with(|| {
                let mut connectors = Connectors::new(settings);
                connectors._held = self.closes_when_idle();
                connectors
            })
            .for_operation();
        drop(kept);
        // Closing connections can take a moment.
        drop(old);
        remotes
    }

    /// Has a thread let go of the connectors that are about to be kept, once nothing has
    /// used them for a while. It ends when what this returns is dropped. Without the thread
    /// they stay until the next operation.
    fn closes_when_idle(self: &Arc<Self>) -> Option<Sender<()>> {
        let (held, gone) = mpsc::channel();
        let (owner, idle) = (Arc::downgrade(self), self.idle);
        let wait = move || {
            let mut left = idle;
            while gone.recv_timeout(left) == Err(RecvTimeoutError::Timeout) {
                match Weak::upgrade(&owner) {
                    Some(owner) => left = owner.rest_of_idle(),
                    None => return,
                }
                if left.is_zero() {
                    return;
                }
            }
        };
        let named = thread::Builder::new().name("gwz-idle".to_owned());
        named.spawn(wait).ok().map(|_| held)
    }

    /// Lets go of the connectors if nothing has used them for long enough. Returns how
    /// long it is until then.
    fn rest_of_idle(&self) -> Duration {
        let mut kept = self.connectors();
        let rested = kept.as_ref().map_or(self.idle, Connectors::rested);
        if rested < self.idle {
            return self.idle - rested;
        }
        let old = kept.take();
        drop(kept);
        drop(old);
        Duration::ZERO
    }

    fn running(&self) -> MutexGuard<'_, Running> {
        self.running.lock().unwrap_or_else(PoisonError::into_inner)
    }

    fn connectors(&self) -> MutexGuard<'_, Option<Connectors>> {
        let connectors = self.connectors.lock();
        connectors.unwrap_or_else(PoisonError::into_inner)
    }
}

/// A thread that has let go of Python, until it holds it again and this is dropped.
struct Away<'owner> {
    owner: &'owner Owner,
    count: fn(&mut Running) -> &mut usize,
}

impl Drop for Away<'_> {
    fn drop(&mut self) {
        *(self.count)(&mut self.owner.running()) -= 1;
        self.owner.ended.notify_all();
    }
}

/// A call or an operation that runs, until this is dropped. What it used of its owner's
/// connections has to be dropped before.
pub(crate) struct Work {
    pub(crate) owner: Arc<Owner>,
    pub(crate) cancel: Cancel,
    number: u64,
}

impl Drop for Work {
    fn drop(&mut self) {
        let mut running = self.owner.running();
        running.cancels.remove(&self.number);
        drop(running);
        self.owner.ended.notify_all();
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_closed_owner_has_cancelled_its_work_and_takes_no_more() {
        let owner = Owner::new(None, true);
        let work = owner.begin(Cancel::new()).unwrap();
        let cancel = work.cancel.clone();
        assert!(!owner.close(Some(Duration::from_millis(10))));
        assert!(cancel.is_cancelled());
        assert!(owner.begin(Cancel::new()).is_err());
        let waiting = Arc::clone(&owner);
        let closing = std::thread::spawn(move || waiting.close(None));
        drop(work);
        assert!(closing.join().unwrap());
    }

    /// At the end of Python, work that has ended is not enough: its thread has to be back.
    #[test]
    fn the_end_waits_for_the_threads_that_come_back_and_lets_none_go() {
        let owner = Owner::new(None, true);
        let soon = Duration::from_millis(10);
        let counts: [fn(&mut Running) -> &mut usize; 2] = [
            |running| &mut running.away,
            |running| &mut running.away_waiting,
        ];
        for count in counts {
            let away = owner.leaves(count).unwrap();
            assert!(owner.close(Some(soon)), "nothing runs");
            assert!(!owner.end(soon));
            drop(away);
        }
        let waits = owner.leaves(|running| &mut running.away_waiting).unwrap();
        assert!(owner.rests_and_all_are_back(Some(soon)));
        drop(waits);
        let away = owner.leaves(|running| &mut running.away).unwrap();
        assert!(!owner.rests_and_all_are_back(Some(soon)));
        let ending = Arc::clone(&owner);
        let end = thread::spawn(move || ending.end(Duration::from_secs(40)));
        drop(away);
        assert!(end.join().unwrap());
        assert!(owner.leaves(|running| &mut running.away).is_err());
    }

    #[test]
    fn connections_are_shared_only_while_they_are_fresh() {
        let owner = Owner::new(None, true);
        let made = |owner: &Owner| owner.connectors().as_ref().map(|kept| kept.made);
        owner.remotes();
        let first = made(&owner).unwrap();
        owner.remotes();
        assert_eq!(made(&owner), Some(first));
        if let Some(old) = first.checked_sub(FRESH) {
            owner.connectors().as_mut().unwrap().made = old;
            owner.remotes();
            assert!(made(&owner).unwrap() >= first);
        }
        owner.close(None);
        assert_eq!(made(&owner), None);

        owner.remotes();
        assert_eq!(made(&owner), None, "kept after it was closed");

        let none = Owner::new(None, false);
        none.remotes();
        assert_eq!(made(&none), None);
    }

    #[test]
    fn connections_are_closed_when_nothing_has_run_for_a_while() {
        let owner = Owner::with_idle(None, true, Duration::from_millis(300));
        let closed = |within: Duration| {
            let end = Instant::now() + within;
            while owner.connectors().is_some() && Instant::now() < end {
                thread::sleep(Duration::from_millis(5));
            }
            owner.connectors().is_none()
        };
        let remotes = owner.remotes();
        assert!(!closed(Duration::from_secs(1)), "closed under an operation");
        // It has reached nothing, and so they are as old as they were.
        drop(remotes);
        assert!(closed(Duration::from_secs(40)));

        // Those of the next one again. What reaches no server does not keep them.
        owner.remotes();
        let end = Instant::now() + Duration::from_secs(40);
        while !closed(Duration::from_millis(20)) {
            assert!(Instant::now() < end, "kept by work that reaches no server");
            drop(owner.begin(Cancel::new()).unwrap());
            drop(owner.connectors().as_ref().map(Connectors::for_operation));
        }
    }

    #[test]
    fn an_operation_that_reaches_a_server_begins_the_wait_anew() {
        let owner = Owner::with_idle(None, true, Duration::from_secs(600));
        let rested = || owner.connectors().as_ref().map(Connectors::rested);
        for reaches in [false, true] {
            let remotes = owner.remotes();
            assert_eq!(rested(), Some(Duration::ZERO));
            thread::sleep(Duration::from_millis(50));
            if reaches {
                // Nobody listens there.
                let to =
                    gwz_git_url::parse("https://127.0.0.1:1/r", gwz_git_url::Platform::native());
                let context = CallContext::new(Cancel::new(), None);
                let choice = Choice::default();
                let connector = &remotes.connector;
                let opened = connector.open(&context, &to, Service::UploadPackList, &choice);
                assert!(opened.is_err());
            }
            let before = Instant::now();
            drop(remotes);
            let rested = rested().unwrap();
            let anew = rested <= before.elapsed();
            assert_eq!(anew, reaches, "{rested:?}");
        }
    }

    #[test]
    fn only_the_last_outputs_are_kept() {
        let owner = Owner::new(Some(2), true);
        let [first, second, third] = [(); 3].map(|()| {
            let (id, _) = owner.diffs.create();
            owner.made_diff(&id);
            id
        });
        assert!(owner.diffs.get(&first).is_err());
        assert!(owner.diffs.get(&second).is_ok() && owner.diffs.get(&third).is_ok());

        let all = Owner::new(None, true);
        let ids = [(); 200].map(|()| {
            let (id, _) = all.diffs.create();
            all.made_diff(&id);
            id
        });
        assert!(ids.iter().all(|id| all.diffs.get(id).is_ok()));
    }
}
