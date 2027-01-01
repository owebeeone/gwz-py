# gwz-py

`gwz-py` provides Python bindings to `gwz-core` and a Python implementation of
the GWZ (Git Workspace Zone) CLI. The CLI keeps the bindings exercised through
real user-facing workflows, helping ensure that Python applications can rely on
the workspace operations exposed by the message-driven core engine.

The `gwz-py` CLI is intended to be functional and follows the same command
model. For general terminal use, the Rust [`gwz`](https://github.com/owebeeone/gwz-cli)
CLI is the primary and more thoroughly tested implementation. Use `gwz-py` when
Python API integration or a Python-distributed CLI is the requirement.

Both the Python API and CLI call the native `gwz-core` extension; the package
does not shell out to or bundle the Rust `gwz` executable. The current package
uses an in-process bridge, while the typed message boundary is designed to also
support a separately hosted core through a remote adapter.

## Install

```sh
python -m pip install gwz
```

The distribution installs the `gwz-py` command and the `gwz` Python package.

## Python API

```python
from pathlib import Path

from gwz import Client


async with Client(root=Path(".")) as client:
    response = await client.status(combined=True)
```

Long-running operations such as clone, materialize, pull, and push also expose
streaming forms for operation progress events. Transfer progress arrives at most
once per member every 100 ms, as in gwz-cli; pass `progress_min_interval_ms=0`
to receive every update. A `request_id` you choose must not match that of an
operation still running; once it has ended, the ID may be used again.

Every method except `log` raises `gwz.GwzOperationError` when the aggregate
status is not `ok`, `noop` or `accepted`. The exception keeps the typed
response in `response`. Its `member_errors` is the response's top-level
`errors`: on a `partial`, `failed` or `rejected` result it holds, first, the
error of each member that failed or was refused; on a `partial` result, the
other members succeeded
([Failed, rejected and partial results](https://owebeeone.github.io/gwz-cli/MachineOutput/#failed-rejected-and-partial-results)).

### A client that lives long

A client owns its connections to servers, its running work, and the events and results of its
operations. `async with` frees all of it at the end, and so does `await client.close()`: what still runs is
cancelled and waited for, and the connections are closed.

- **Connections** are used again by the client's later calls, and closed a minute after the last call that used
  one.
  Over SSH a later call first checks that `known_hosts` still lists the server, and has your key sign
  once more, so a key that asks for a touch asks once for each call. If your agent would offer a new key first
  now, or the server wanted two keys, the call signs in anew. Over HTTPS each call asks the credential helper anew. After ten minutes a call makes new connections in any case, and reads the trusted
  certificates again; `close` does that at once. With `Client(keep_connections=False)` every call makes its own.
- **The environment**, such as `https_proxy` and `SSH_AUTH_SOCK`, is read at the start of each call.
- **Records**: the events and results of the last 100 operations that have ended can be asked for.
  `Client(keep_operations=10)` keeps fewer, and `None` keeps all. Keep at least as many as run at once.
  The same number of outputs of `diff` and of `log` is kept.
- **The end of Python** cancels what still runs and waits for it. What waits for a server ends at once. What
  changes files in a working tree is finished first, so that no half of it stays behind.
- **Many calls at once** take turns on at most 32 threads of the client. So use one client for them: a
  function such as `gwz.status()` makes a client for itself each time, and hundreds of those at once can run
  out of files that the system lets a program open.
- **A `fork`**, as `multiprocessing` can do it: in the child, the client begins anew with connections of its own.
  On macOS, start a child that uses HTTPS with `spawn` instead: the system's own check of certificates may not
  work there after a `fork`.
- **A bridge that you give** to a client with `bridge=` is yours to close.

## Python CLI

```sh
gwz-py --help
gwz-py status
gwz-py diff
gwz-py log
```

Workspace concepts and workflows are shared with the Rust CLI. Start with the
[GWZ Quick Start](https://owebeeone.github.io/gwz-cli/QuickStart/) and use the
[repository lifecycle guide](https://owebeeone.github.io/gwz-cli/RepoLifecycle/)
for create, publish, detach, attach, and identity-verification behavior.

Ctrl-C acts as in the Rust CLI (see `gwz commit` and `gwz forall` there), and
the process then dies of SIGINT, or exits `130` on Windows. A `commit` or `tag`
finishes its report first, unless there is a second Ctrl-C. So does what works
with remotes (`clone`, `fetch`, `init`, `materialize`, `pull`, `push`,
`repo clone`, `tag`). That is at once, except while a repository in a folder of this
machine is read or written: it is waited for. A second Ctrl-C ends it at once.

In a Python program, `client.commit` and `client.tag` run `git` with its hooks
and signer, which get the terminal. A Ctrl-C then reaches only them: Python
raises no `KeyboardInterrupt`, and the call fails with a `GwzBridgeError` whose
`code` is `Cancelled`. A loop that catches `GwzError` must look for that code if
Ctrl-C is to stop it. `client.bridge.cancel()` ends the running calls in the same
way, and those that work with remotes too: they start no other repository, and
their response or error says what was done. Later calls of the client work as before.

Cancelling the asyncio task of a call, or of the loop over a `*_stream`, does the
same to that call alone, and `CancelledError` comes once the call has ended. The
Python process goes on in each case. A call that waits for a server ends at once. One
that reads or writes a repository in a folder of this machine ends when that is done.

A server that does not answer is given up after the limit set with
`client.configure_transport_timeout`, over SSH and HTTPS alike; 0 is no limit. Over
HTTPS and HTTP, connecting always ends after 60 seconds and signing in after 5
minutes. For each `http://` server a client gives Python's `UserWarning`: what is sent
there is not encrypted.

### Unified commit log

`gwz-py log` renders the same core commit-log records as the Rust CLI. Its
compact default shows the recorded date, workspace-relative member set,
short hash, and subject. Use `gwz-py log --full --body` for git-style blocks
with the complete member table and commit body. Human degradations are written
to stderr; output is never paged, and `--color=auto` colors only a terminal.

`--json` emits one `{"schema": "gwz.log/v0", "records": [...]}` document.
`--jsonl` begins with the schema header and then emits one entry or degradation
record per line. Both machine forms are byte-compatible with Rust `gwz` for
the same protocol records, including the explicit `lossy` flag for source
bytes converted to U+FFFD.

## Native Bridge And Repository Lifecycle

The asynchronous client sends generated protocol requests through the native
extension. For example:

```python
from pathlib import Path

from gwz import Client


async with Client(root=Path("/work/ws")) as client:
    await client.clone_repo_member(
        "git@github.com:org/shared.git",
        "libs/shared",
        member_id="mem_shared",
        source_id="src_shared",
    )
    await client.detach_repo_member("mem_shared")
    await client.attach_repo_member("mem_shared")
```

Use `clone_repo_member_stream(...)` when the caller needs clone progress. The
native core verifies snapshot and marker commit evidence before reactivating a
historical designation; it does not fetch missing history automatically.

## Development

Install the development dependencies and run the Python tests:

```sh
python -m pip install -e ".[dev]"
python run_tests.py
```

Cross-driver tests need a `gwz` CLI. `GWZ_RUST_BIN` names one explicitly and is
always honoured; otherwise the runner builds the sibling `gwz-cli` checkout and
picks the binary up from where cargo actually put it. A `gwz-cli` that is a
member of the cargo workspace above it (its parent `Cargo.toml` lists it under
`[workspace] members`) is built into the *workspace* `target/`, so that one is
preferred and any leftover `gwz-cli/target/debug/gwz` is ignored; a standalone
`gwz-cli` checkout uses its own `target/`. The runner prints the binary it chose
and the reason.

Build the native extension locally:

```sh
python -m maturin develop
python -m pytest src/tests/test_native_bridge.py -q
```

Check or regenerate the protocol API against the sibling `gwz-core` checkout:

```sh
python scripts/check_protocol_drift.py
python scripts/regen_protocol.py --check
```

`cargo test` runs the extension's Rust unit tests. They link the libpython of
the interpreter PyO3 finds, an active virtualenv's or the `python` on `PATH`;
maturin builds the extension itself without libpython.

The release smoke test builds and repairs a wheel, installs it in a fresh
environment, exercises the installed CLI against a workspace fixture, and
checks operation events and materialized state:

```sh
python scripts/package_smoke.py
```

## Platform And Status

Status: alpha.

CI validates macOS, Linux, and Windows. Source builds require Rust 1.95 or newer
and a C compiler when a wheel is not available. HTTPS and SSH are
built in; which SSH keys and servers are accepted is in the
[SSH guide](https://owebeeone.github.io/gwz-cli/commands/auth/).

If `gwz._gwz_core` is missing in a development checkout, run
`python -m maturin develop` from this directory.

## License

`gwz-py` is licensed under the GNU General Public License, version 2 or (at your option)
any later version (`GPL-2.0-or-later`). Some libraries that it uses over SSH are under the
Apache License 2.0 alone, which goes with version 3 and not with version 2, so its wheels as a whole
come under version 3. The texts are in `LICENSE` (version 2) and `LICENSE-GPL-3.0`.
