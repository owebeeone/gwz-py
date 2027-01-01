"""What a client owns, and for how long: its running work, its connections, its records."""

from __future__ import annotations

import asyncio
import contextlib
import gc
import os
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest

from gwz import Client
from gwz.bridge import _Calls
from gwz.errors import GwzError, GwzOperationError
from native_helpers import create_workspace_with_member, git, native_client, native_module

# Far longer than anything here takes, so that only a hang reaches it.
LONG = 40.0


@pytest.fixture
def workspace(tmp_path: Path, core_process: str) -> Path:
    native_module()
    root = tmp_path / "ws"
    root.mkdir()
    create_workspace_with_member(root)
    return root


@pytest.fixture
def silent(workspace: Path) -> Iterator[socket.socket]:
    """The remote of the member, which never answers."""
    with socket.create_server(("127.0.0.1", 0)) as server:
        server.settimeout(LONG)
        point(workspace, f"http://127.0.0.1:{server.getsockname()[1]}/app")
        yield server


def point(workspace: Path, url: str) -> None:
    repo = workspace / "repos/app"
    with contextlib.suppress(subprocess.CalledProcessError):
        git(repo, "remote", "remove", "origin")
    git(repo, "remote", "add", "origin", url)
    asyncio.run(native_client(workspace).repo_sync("repos/app"))


def asked(server: socket.socket) -> socket.socket:
    """The connection on which gwz has asked for something."""
    connection, _ = server.accept()
    connection.settimeout(LONG)
    assert connection.recv(1)
    return connection


# It ends while its call waits for the server, as the line that it reads tells it.
PROGRAM = """
import asyncio, sys, threading
from gwz import Client
from gwz.bridge import _Calls

async def main():
    client = Client(root=sys.argv[1])
    how = sys.argv[2]
    if how == "call":
        work = client.fetch()
    else:
        async def listen():
            async for _ in client.fetch_stream():
                pass
        work = listen()
    task = asyncio.create_task(work)
    while not waiting.is_set():
        await asyncio.sleep(0.01)
    if sys.argv[3] == "cancelled":
        client.bridge.cancel()
    # With "ended", `asyncio.run` cancels the task; with "forgotten" nobody does.
    if sys.argv[4] == "forgotten":
        loop.stop()
        await asyncio.sleep(60)

waiting = threading.Event()
def listen():
    sys.stdin.readline()
    waiting.set()
threading.Thread(target=listen, daemon=True).start()
loop = asyncio.new_event_loop()
if sys.argv[4] == "forgotten":
    loop.create_task(main())
    loop.run_forever()
else:
    loop.close()
    asyncio.run(main())
"""


@pytest.mark.parametrize("loop", ["ended", "forgotten"])
@pytest.mark.parametrize("cancel", ["cancelled", "not"])
@pytest.mark.parametrize("how", ["call", "submit"])
def test_python_ends_while_a_fetch_waits_for_a_server(
    workspace: Path, silent: socket.socket, how: str, cancel: str, loop: str
) -> None:
    program = subprocess.Popen(
        [sys.executable, "-c", PROGRAM, str(workspace), how, cancel, loop],
        stdin=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        with asked(silent):
            began = time.monotonic()
            _, errors = program.communicate(b"\n", timeout=LONG)
            took = time.monotonic() - began
    finally:
        program.kill()
    assert program.returncode == 0, errors.decode()
    assert took < 2, (took, errors.decode())
    assert b"Fatal" not in errors, errors.decode()


def test_closing_a_client_ends_its_work_and_the_next_call_begins_anew(
    workspace: Path, silent: socket.socket
) -> None:
    async def main() -> None:
        client = Client(root=workspace)
        bridge = client.bridge
        fetch = asyncio.create_task(client.fetch())
        connection = await asyncio.to_thread(asked, silent)
        began = time.monotonic()
        await client.close()
        assert time.monotonic() - began < 2
        with pytest.raises(GwzOperationError) as error:
            await fetch
        assert "cancelled" in str(error.value.member_errors)
        connection.settimeout(LONG)
        with contextlib.suppress(ConnectionError):
            while connection.recv(4096):
                pass
        connection.close()
        with pytest.raises(GwzError, match="the client is closed"):
            await Client(root=workspace, bridge=bridge).ls()
        # What it has kept can be read, until something new begins.
        with pytest.raises(GwzError, match="not found .*the last 100 are kept"):
            await client.operation_result("op_none")
        await client.ls()
        assert client.bridge is not bridge
        await client.close()
        await client.close()

    asyncio.run(main())


# It ends once the first of many files is written.
WRITER = """
import asyncio, sys
from pathlib import Path
from gwz import Client
from gwz.bridge import _Calls

async def main():
    client = Client(root=sys.argv[1])
    task = asyncio.create_task(client.stash(op="push"))
    first = Path(sys.argv[2])

    def changed():
        try:
            return first.stat().st_size == len("changed")
        except OSError:
            return False

    while not task.done() and changed():
        await asyncio.sleep(0)
    print("done" if task.done() else "at work", flush=True)

asyncio.run(main())
"""


def test_python_ends_only_when_the_working_tree_is_whole(workspace: Path) -> None:
    repo = workspace / "repos/app"
    files = [repo / f"{number:04}" for number in range(3000)]
    for text in ("first", "changed"):
        for file in files:
            file.write_text(text)
        if text == "first":
            git(repo, "add", "-A")
            git(repo, "commit", "-q", "-m", "many")
    program = [sys.executable, "-c", WRITER, str(workspace), str(files[0])]
    ended = subprocess.run(program, capture_output=True, text=True, timeout=LONG * 3)
    assert (ended.returncode, ended.stdout) == (0, "at work\n"), ended.stderr
    assert git(repo, "status", "--porcelain") == ""
    assert len(git(repo, "stash", "list").splitlines()) == 1


def test_a_stream_that_is_read_while_the_client_is_closed_says_so(
    workspace: Path, silent: socket.socket
) -> None:
    async def main() -> None:
        client = Client(root=workspace)
        bridge = client.bridge

        async def listen() -> None:
            async for _ in client.fetch_stream():
                pass

        listening = asyncio.create_task(listen())
        with await asyncio.to_thread(asked, silent):
            await client.close()
            with pytest.raises(GwzOperationError) as error:
                await listening
        assert "cancelled" in str(error.value.member_errors)
        assert client._read_bridge is bridge

    asyncio.run(main())


def test_a_given_bridge_is_not_the_clients_to_close(workspace: Path) -> None:
    async def main() -> None:
        given = Client().bridge
        for _ in range(2):
            async with Client(root=workspace, bridge=given) as client:
                await client.ls()

    asyncio.run(main())


def test_a_bridge_of_another_kind_is_not_closed_either() -> None:
    closed: list[bool] = []

    class Bridge:
        async def close(self) -> None:
            closed.append(True)

    async def main() -> None:
        async with Client(bridge=Bridge()) as client:  # type: ignore[arg-type]
            await client.close()

    asyncio.run(main())
    assert closed == []


def test_many_calls_at_once_share_a_few_threads(workspace: Path) -> None:
    most = 0

    async def main() -> None:
        nonlocal most
        async with Client(root=workspace) as client:
            calls = [asyncio.create_task(client.status()) for _ in range(300)]
            # One that is cancelled while it waits its turn does not wait for it.
            await asyncio.sleep(0)
            calls[-1].cancel()
            with pytest.raises(asyncio.CancelledError):
                await calls.pop()
            while not all(call.done() for call in calls):
                most = max(most, sum(thread.name == "gwz" for thread in threading.enumerate()))
                await asyncio.sleep(0.001)
            await asyncio.gather(*calls)

    asyncio.run(main())
    assert most <= 32


def test_as_many_threads_work_as_are_allowed_and_no_more() -> None:
    calls = _Calls(3)
    go_on, all_done = threading.Event(), threading.Event()
    begun, done = threading.Semaphore(0), []

    def work() -> None:
        begun.release()
        go_on.wait(60)
        done.append(threading.current_thread())
        if len(done) == 20:
            all_done.set()

    for _ in range(20):
        calls.start(work)
    for _ in range(3):
        assert begun.acquire(timeout=60)
    assert not begun.acquire(timeout=0.05)
    go_on.set()
    assert all_done.wait(60)
    assert len(set(done)) == 3


def test_a_forgotten_client_stays_for_the_end_only_while_it_works(
    workspace: Path, silent: socket.socket, monkeypatch: pytest.MonkeyPatch
) -> None:
    at_end: list[Callable[[], None]] = []
    recorder = SimpleNamespace(register=at_end.append, unregister=at_end.remove)
    monkeypatch.setattr("gwz.bridge.atexit", recorder)
    idle = native_client(workspace)
    asyncio.run(idle.ls())
    assert len(at_end) == 1
    del idle
    gc.collect()
    assert at_end == []

    async def begin() -> None:
        client = Client(root=workspace)
        events = client.fetch_stream()
        listening = asyncio.ensure_future(anext(events))
        connection = await asyncio.to_thread(asked, silent)
        connections.append(connection)
        await listening

    connections: list[socket.socket] = []
    asyncio.run(begin())
    gc.collect()
    assert len(at_end) == 1
    # And the end waits for it, cancelled.
    started = time.monotonic()
    at_end[0]()
    assert time.monotonic() - started < LONG / 2
    connections[0].close()
    # When the work has ended, it does not stay any longer.
    while at_end:
        assert time.monotonic() - started < LONG
        time.sleep(0.01)


# Children that have nothing to do with the client, or close it, or use it. Each ends as a
# program does, except for the one that only drops it.
FORK = """
import asyncio, gc, os, sys
from gwz import Client
from gwz.bridge import _Calls
from gwz.errors import GwzError
from gwz.protocol.generated import TransportOptions

client = Client(root=sys.argv[1])
key = {}
if len(sys.argv) > 2:
    key["transport"] = TransportOptions(default_identity=sys.argv[2], remote_identities=[], url_scheme=None)

def fetch():
    try:
        asyncio.run(client.fetch(**key))
    except GwzError as error:
        print(getattr(error, "member_errors", error), file=sys.stderr)

fetch()
for how in ("exit", "drop", "close", "use"):
    child = os.fork()
    if child == 0:
        if how == "drop":
            del client
            gc.collect()
            os._exit(0)
        if how == "close":
            asyncio.run(client.close())
        if how == "use":
            fetch()
            fetch()
        sys.exit(0)
    fetch()
    _, status = os.waitpid(child, 0)
    if status:
        sys.exit(f"{how}: {os.waitstatus_to_exitcode(status)}")
    fetch()
"""


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no fork")
def test_a_child_after_a_fork_leaves_the_connections_of_its_parent_alone(workspace: Path) -> None:
    with socket.create_server(("127.0.0.1", 0)) as server:
        seen: list[bytes] = []
        ends: list[int] = []
        threading.Thread(target=answer, args=(server, seen, ends), daemon=True).start()
        point(workspace, f"http://127.0.0.1:{server.getsockname()[1]}/app")
        program = [sys.executable, "-W", "ignore", "-c", FORK, str(workspace)]
        ended = subprocess.run(program, capture_output=True, text=True, timeout=LONG * 3)
        assert ended.returncode == 0, ended.stderr
        end = time.monotonic() + LONG
        while len(ends) < 2:
            assert time.monotonic() < end, (seen, ends)
            time.sleep(0.01)
        # Nine of the parent, and two of the child that used the client.
        assert sorted(ends) == [2, 9], seen


def test_the_last_operations_can_be_asked_for_their_results(workspace: Path) -> None:
    with pytest.raises(ValueError):
        Client(root=workspace, keep_operations=0).bridge  # noqa: B018

    async def main() -> None:
        async with Client(root=workspace, keep_operations=2) as client:
            operations = []
            for _ in range(3):
                async for event in client.fetch_stream():
                    last = event.operation_id
                operations.append(last)
            for operation in operations[1:]:
                result = await client.bridge.operation_result(operation)
                assert result.operation_id == operation
            with pytest.raises(GwzError, match="not found .*the last 2 are kept"):
                await client.bridge.operation_result(operations[0])

    bare = workspace.parent / "app.git"
    subprocess.run(["git", "clone", "-q", "--bare", str(workspace / "repos/app"), str(bare)], check=True)
    point(workspace, str(bare))
    asyncio.run(main())


def answer(server: socket.socket, seen: list[bytes], ends: list[int] | None = None) -> None:
    """Says to all that it has nothing, and keeps the connection. `ends` gets how many
    requests each one had."""

    def serve(connection: socket.socket) -> None:
        count = 0
        with contextlib.suppress(OSError), connection:
            while request := connection.recv(65536):
                seen.append(request.split(b"\r\n")[0])
                count += 1
                connection.sendall(b"HTTP/1.1 404 No\r\nContent-Length: 0\r\n\r\n")
            seen.append(b"closed")
        if ends is not None:
            ends.append(count)

    with contextlib.suppress(OSError):
        while True:
            threading.Thread(target=serve, args=(server.accept()[0],), daemon=True).start()


def test_a_hundred_operations_are_kept_if_nobody_says_how_many(workspace: Path) -> None:
    async def main() -> None:
        async with Client(root=workspace) as client:
            operations = [(await client.ls()).response.meta.operation_id]
            for _ in range(101):
                async for event in client.fetch_stream():
                    last = event.operation_id
                operations.append(last)
            await client.operation_result(operations[2])
            with pytest.raises(GwzError, match="not found .*the last 100 are kept"):
                await client.operation_result(operations[1])

    bare = workspace.parent / "app.git"
    subprocess.run(["git", "clone", "-q", "--bare", str(workspace / "repos/app"), str(bare)], check=True)
    point(workspace, str(bare))
    asyncio.run(main())


def test_a_cancelled_call_leaves_the_connections_of_others(workspace: Path, silent: socket.socket) -> None:
    seen: list[bytes] = []
    ends: list[int] = []

    async def main() -> None:
        async with Client(root=workspace) as client:
            first = asyncio.create_task(client.fetch())
            connection = await asyncio.to_thread(asked, silent)
            threading.Thread(target=answer, args=(silent, seen, ends), daemon=True).start()
            with pytest.raises(GwzOperationError):
                await client.fetch()
            first.cancel()
            with pytest.raises(asyncio.CancelledError):
                await first
            connection.close()
            with pytest.raises(GwzOperationError):
                await client.fetch()

    asyncio.run(main())
    end = time.monotonic() + LONG
    while not ends:
        assert time.monotonic() < end, seen
        time.sleep(0.01)
    assert ends == [2], seen


def test_the_environment_is_read_at_each_operation_and_closing_closes_the_connections(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("http_proxy", "all_proxy", "ALL_PROXY", "no_proxy", "NO_PROXY"):
        monkeypatch.delenv(name, raising=False)
    with (
        socket.create_server(("127.0.0.1", 0)) as server,
        socket.create_server(("127.0.0.1", 0)) as proxy,
    ):
        direct: list[bytes] = []
        through: list[bytes] = []
        for listener, seen in ((server, direct), (proxy, through)):
            threading.Thread(target=answer, args=(listener, seen), daemon=True).start()
        url = f"http://localhost:{server.getsockname()[1]}/app"
        point(workspace, url)

        async def main() -> None:
            async with Client(root=workspace) as client:
                for address in (None, f"http://127.0.0.1:{proxy.getsockname()[1]}"):
                    if address is not None:
                        monkeypatch.setenv("http_proxy", address)
                    with pytest.raises(GwzOperationError):
                        await client.fetch()
                    assert bool(through) == (address is not None)

        asyncio.run(main())
        assert url.encode() in through[0]
        end = time.monotonic() + LONG
        while b"closed" not in through or b"closed" not in direct:
            assert time.monotonic() < end, (direct, through)
            time.sleep(0.01)


def threads() -> int:
    if sys.platform == "linux":
        return len(list(Path("/proc/self/task").iterdir()))
    listed = subprocess.run(["ps", "-M", "-p", str(os.getpid())], capture_output=True, text=True, check=True)
    return len(listed.stdout.splitlines()) - 1


@pytest.mark.skipif(sys.platform == "win32", reason="Windows does not list them without more")
def test_closing_a_client_leaves_no_thread(workspace: Path) -> None:
    with socket.create_server(("127.0.0.1", 0)) as server:
        seen: list[bytes] = []
        threading.Thread(target=answer, args=(server, seen), daemon=True).start()
        point(workspace, f"http://127.0.0.1:{server.getsockname()[1]}/app")

        async def main() -> None:
            # What answers the connection of a client is a thread too, until that ends.
            before = threads()
            for _ in range(3):
                async with Client(root=workspace) as client:
                    with pytest.raises(GwzOperationError):
                        await client.fetch()
                    assert threads() > before
            end = time.monotonic() + LONG
            while threads() > before:
                assert time.monotonic() < end, (threads(), before)
                await asyncio.sleep(0.01)

        asyncio.run(main())
