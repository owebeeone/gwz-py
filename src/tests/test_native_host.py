"""What a client owns, and for how long: its running work, its connections, its records."""

from __future__ import annotations

import asyncio
import contextlib
import os
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from gwz import Client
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
        await client.ls()
        assert client.bridge is not bridge
        await client.close()
        await client.close()

    asyncio.run(main())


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


def answer(server: socket.socket, seen: list[bytes]) -> None:
    """Says to all that it has nothing, and keeps the connection."""

    def serve(connection: socket.socket) -> None:
        with contextlib.suppress(OSError), connection:
            while request := connection.recv(65536):
                seen.append(request.split(b"\r\n")[0])
                connection.sendall(b"HTTP/1.1 404 No\r\nContent-Length: 0\r\n\r\n")
            seen.append(b"closed")

    with contextlib.suppress(OSError):
        while True:
            threading.Thread(target=serve, args=(server.accept()[0],), daemon=True).start()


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
