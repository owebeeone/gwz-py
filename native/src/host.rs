//! What one client owns: its connections, its running work, its records and its outputs.

use std::collections::HashMap;
use std::sync::{Arc, Condvar, Mutex, MutexGuard, PoisonError};
use std::time::{Duration, Instant};

use gwz_connect::{Connector, Several};
use gwz_core::git::Cancel;
use gwz_core::model::{ErrorCode, ModelError, ModelResult};
use gwz_core::{diff::DiffLogRegistry, operation::CommitLogOutputRegistry};
use gwz_http::Http;
use gwz_ssh::Ssh;

use crate::operations::OperationStore;
use crate::shims::{self, Remotes};

/// How long connections are kept at most. What a connector reads only once, such as the
/// trusted certificates, is as old as this at most.
const FRESH: Duration = Duration::from_secs(600);

pub(crate) struct Owner {
    pub(crate) records: Arc<OperationStore>,
    pub(crate) diffs: DiffLogRegistry,
    pub(crate) logs: CommitLogOutputRegistry,
    /// Whether an operation may use the connections of an earlier one.
    keeps_connections: bool,
    connectors: Mutex<Option<Connectors>>,
    running: Mutex<Running>,
    ended: Condvar,
}

#[derive(Default)]
struct Running {
    closed: bool,
    begun: u64,
    /// What ends each call and each submitted operation, by the number it began with.
    cancels: HashMap<u64, Cancel>,
}

/// What operations share, as long as their settings are the same.
struct Connectors {
    made: Instant,
    settings: (gwz_http::Settings, Option<gwz_ssh::Settings>),
    http: Http,
    ssh: Option<Ssh>,
}

impl Connectors {
    fn new(settings: (gwz_http::Settings, Option<gwz_ssh::Settings>)) -> Self {
        let (http, ssh) = settings.clone();
        let home = ssh.as_ref().map(|ssh| ssh.home.clone());
        let http = Http::new(http).warning(shims::warn);
        Self {
            made: Instant::now(),
            settings,
            http: http.ruled_by(move || gwz_core::git::sign_in_rules(home.as_deref())),
            ssh: ssh.map(Ssh::new),
        }
    }

    fn for_operation(&self) -> Remotes {
        let mut connectors: Vec<Arc<dyn Connector>> = vec![Arc::new(self.http.for_operation())];
        if let Some(ssh) = &self.ssh {
            connectors.push(Arc::new(ssh.for_operation()));
        }
        Remotes {
            connector: Arc::new(Several(connectors)),
            home: self.settings.1.as_ref().map(|ssh| ssh.home.clone()),
        }
    }
}

impl Owner {
    pub(crate) fn new(keep_operations: Option<usize>, keeps_connections: bool) -> Arc<Self> {
        Arc::new(Self {
            records: OperationStore::new(keep_operations),
            diffs: DiffLogRegistry::new(),
            logs: CommitLogOutputRegistry::new(),
            keeps_connections,
            connectors: Mutex::default(),
            running: Mutex::default(),
            ended: Condvar::new(),
        })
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
        let mut running = self.running();
        while !running.cancels.is_empty() {
            let left = most.map(|most| most.saturating_sub(began.elapsed()));
            if left == Some(Duration::ZERO) {
                return false;
            }
            let left = left.unwrap_or(Duration::MAX);
            let woken = self.ended.wait_timeout(running, left);
            running = woken.unwrap_or_else(PoisonError::into_inner).0;
        }
        true
    }

    /// What reaches remotes, for one operation. It reads the environment anew.
    pub(crate) fn remotes(&self) -> Remotes {
        let silence = gwz_core::git::server_silence();
        let settings = (
            gwz_http::Settings::from_environment(silence, env!("CARGO_PKG_VERSION")),
            gwz_ssh::Settings::from_environment(silence),
        );
        if !self.keeps_connections {
            return Connectors::new(settings).for_operation();
        }
        let mut kept = self.connectors();
        let good = |kept: &Connectors| kept.settings == settings && kept.made.elapsed() < FRESH;
        let old = kept.take_if(|kept| !good(kept));
        let remotes = kept
            .get_or_insert_with(|| Connectors::new(settings))
            .for_operation();
        drop(kept);
        // Closing connections can take a moment.
        drop(old);
        remotes
    }

    fn running(&self) -> MutexGuard<'_, Running> {
        self.running.lock().unwrap_or_else(PoisonError::into_inner)
    }

    fn connectors(&self) -> MutexGuard<'_, Option<Connectors>> {
        let connectors = self.connectors.lock();
        connectors.unwrap_or_else(PoisonError::into_inner)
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
        self.owner.running().cancels.remove(&self.number);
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

        let none = Owner::new(None, false);
        none.remotes();
        assert_eq!(made(&none), None);
    }
}
