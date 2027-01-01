"""What Ctrl-C does to the real command line, typed at a terminal of the test's own."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import signal
import socket
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from gwz.errors import GwzOperationError
from gwz.protocol.generated import FetchRequest
from native_helpers import commit_file, create_workspace_with_member, git, native_client, native_module

if sys.platform == "win32":
    pytest.skip("the console is tested with the Rust CLI, whose core this is", allow_module_level=True)

import pty

# Far longer than anything here takes, so that only a hang reaches it.
LONG = 40.0
# It takes a moment over Ctrl-C, more than the quarter of a second after which
# `subprocess.run` would kill it.
TIDY = "trap 'sleep 0.6; : >tidied; exit 0' INT; : >ready; while :; do sleep 0.05; done"
# It goes on without its terminal as well.
DEAF = (
    "trap '' HUP; trap ': >told' INT; : >ready; while [ ! -e stop ]; do sleep 0.05; done; "
    ": >finished"
)


def eventually(what: str, holds: Callable[[], object]) -> None:
    end = time.monotonic() + LONG
    while not holds():
        assert time.monotonic() < end, f"never: {what}"
        time.sleep(0.01)


class Session:
    """A program that leads a session of its own on a new terminal."""

    def __init__(self, root: Path, *command: str) -> None:
        self.pid, self.keyboard = pty.fork()
        if self.pid == 0:
            os.chdir(root)
            for number in (signal.SIGINT, signal.SIGQUIT):
                signal.signal(number, signal.SIG_DFL)
            os.execvp(command[0], command)
        os.set_blocking(self.keyboard, False)
        self.screen = ""
        self.status: int | None = None

    def press_ctrl_c(self) -> None:
        os.write(self.keyboard, b"\x03")

    def wait_for_end(self) -> None:
        eventually("the program ends", self._ended)

    def ends_within(self, seconds: float) -> bool:
        end = time.monotonic() + seconds
        while not self._ended():
            if time.monotonic() > end:
                return False
            time.sleep(0.01)
        return True

    def _ended(self) -> bool:
        if self.status is not None:
            return True
        try:
            self.screen += os.read(self.keyboard, 4096).decode(errors="replace")
        except OSError:
            pass
        pid, status = os.waitpid(self.pid, os.WNOHANG)
        if pid:
            self.status = status
        return bool(pid)

    def assert_died_of_ctrl_c(self) -> None:
        self.wait_for_end()
        assert self.status is not None
        assert os.WIFSIGNALED(self.status) and os.WTERMSIG(self.status) == signal.SIGINT, self.screen

    def close(self) -> None:
        if self.status is None:
            os.kill(self.pid, signal.SIGKILL)
            os.waitpid(self.pid, 0)
        os.close(self.keyboard)


@pytest.fixture
def start() -> Iterator[Callable[..., Session]]:
    sessions: list[Session] = []

    def start(root: Path, *command: str) -> Session:
        sessions.append(Session(root, *command))
        return sessions[-1]

    yield start
    for session in sessions:
        session.close()


@pytest.fixture
def workspace(tmp_path: Path) -> Iterator[Path]:
    """Two members with something to commit. The hook of the second hangs."""
    native_module()
    root = tmp_path / "ws"
    root.mkdir()
    app, _ = create_workspace_with_member(root)
    asyncio.run(native_client(root).create_repo("repos/lib", member_id="mem_lib", source_id="src_lib"))
    lib = root / "repos/lib"
    commit_file(lib, "README.md", "one\n", "initial")
    for repo in (app, lib):
        (repo / "README.md").write_text("two\n", encoding="utf-8")
        git(repo, "config", "core.hooksPath", ".git/hooks")
        git(repo, "config", "commit.gpgSign", "false")
        git(repo, "add", "README.md")
    hook = lib / ".git/hooks/pre-commit"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text("#!/bin/sh\n: >ready\nexec sleep 60\n")
    hook.chmod(0o755)
    yield root
    for repo in (app, lib):
        (repo / "stop").touch()


GWZ = (sys.executable, "-m", "gwz.cli")


@pytest.mark.parametrize("output", ["", "text", "--json", "--jsonl"])
def test_ctrl_c_in_a_hook_ends_it_and_names_what_is_already_committed(
    workspace: Path, start: Callable[..., Session], output: str
) -> None:
    repos = [workspace / "repos/app", workspace / "repos/lib"]
    before = [git(repo, "rev-parse", "HEAD") for repo in repos]
    session = start(workspace, *GWZ, *([output] if output.startswith("-") else []), "commit", "-m", "work")
    eventually("the hook runs", (repos[1] / "ready").exists)
    if output == "":
        # It reaches Python alone, as Ctrl-C does before the hook has the terminal.
        os.kill(session.pid, signal.SIGINT)
    else:
        session.press_ctrl_c()
    session.assert_died_of_ctrl_c()

    after = [git(repo, "rev-parse", "HEAD") for repo in repos]
    assert after[0] != before[0] and after[1] == before[1]
    assert not (repos[1] / ".git/index.lock").exists()
    text = session.screen
    if output.startswith("-"):
        answer = json.loads(text[text.index("{") :])
        assert answer["errors"][0]["code"] == "Cancelled"
        text = answer["errors"][0]["message"]
    assert "Already committed: repos/app." in text
    assert "`gwz capture`" in text


def test_one_ctrl_c_ends_a_shell_script_that_commits_in_a_loop(
    workspace: Path, start: Callable[..., Session]
) -> None:
    commit = " ".join(f"'{word}'" for word in (*GWZ, "commit", "-m", "work"))
    session = start(workspace, "sh", "-c", f"for r in 1 2 3; do echo $r >>rounds; {commit}; done; :")
    eventually("the hook runs", (workspace / "repos/lib/ready").exists)
    session.press_ctrl_c()
    session.assert_died_of_ctrl_c()
    assert (workspace / "rounds").read_text() == "1\n"


def test_ctrl_c_in_a_forall_command_is_the_commands_and_no_other_is_started(
    workspace: Path, start: Callable[..., Session]
) -> None:
    session = start(workspace, *GWZ, "forall", "-c", TIDY)
    eventually("the command runs", (workspace / "repos/app/ready").exists)
    session.press_ctrl_c()
    session.assert_died_of_ctrl_c()
    assert (workspace / "repos/app/tidied").exists()
    assert not (workspace / "repos/lib/ready").exists()
    assert "interrupted after 1 of 2 " in session.screen


def test_a_second_ctrl_c_ends_forall_and_not_its_command(
    workspace: Path, start: Callable[..., Session]
) -> None:
    session = start(workspace, *GWZ, "forall", "-c", DEAF)
    eventually("the command runs", (workspace / "repos/app/ready").exists)
    session.press_ctrl_c()
    eventually("the command is told", (workspace / "repos/app/told").exists)
    # The program may not have seen the first one yet, and two at once count as one.
    for _ in range(5):
        session.press_ctrl_c()
        if session.ends_within(5):
            break
    session.assert_died_of_ctrl_c()
    (workspace / "repos/app/stop").touch()
    eventually("the command finishes", (workspace / "repos/app/finished").exists)


def test_a_gwz_in_the_background_of_a_script_leaves_ctrl_c_to_the_script(
    workspace: Path, start: Callable[..., Session]
) -> None:
    commit = " ".join(f"'{word}'" for word in (*GWZ, "commit", "-m", "work"))
    session = start(workspace, "sh", "-c", f"{commit} & wait; echo on >on")
    eventually("the hook runs", (workspace / "repos/lib/ready").exists)
    session.press_ctrl_c()
    session.wait_for_end()
    assert not (workspace / "on").exists(), session.screen


# The Ctrl-C comes before the call's first program, when there is none to end.
BETWEEN_PROGRAMS = """
import os, signal, sys, time
from gwz import bridge, cli
class Host:
    def __init__(self, real):
        self.real = real
    def __getattr__(self, name):
        return getattr(self.real, name)
    def call(self, method, *rest):
        interrupt(method, rest)
        return self.real.call(method, *rest)
def interrupt(method, rest):
    if method in ("commit", "status"):
        os.kill(os.getpid(), signal.SIGINT)
        while not rest[3].is_cancelled():
            time.sleep(0.01)
begin = bridge.NativeCoreBridge.__init__
def begin_with_host(self, *given, **chosen):
    begin(self, *given, **chosen)
    self._opened = Host(self._host)
bridge.NativeCoreBridge.__init__ = begin_with_host
sys.exit(cli.main(sys.argv[1:]))
"""


@pytest.mark.parametrize("output", ["text", "--json"])
def test_ctrl_c_between_two_programs_of_a_commit_stops_it_with_a_report(
    workspace: Path, start: Callable[..., Session], output: str
) -> None:
    before = git(workspace / "repos/app", "rev-parse", "HEAD")
    options = [output] if output.startswith("-") else []
    session = start(
        workspace, sys.executable, "-c", BETWEEN_PROGRAMS, *options, "commit", "-m", "work"
    )
    session.assert_died_of_ctrl_c()
    assert git(workspace / "repos/app", "rev-parse", "HEAD") == before
    if options:
        assert json.loads(session.screen)["errors"][0]["code"] == "Cancelled"
    else:
        assert session.screen.strip().endswith("git commit was stopped: the operation was cancelled")
        assert "Traceback" not in session.screen


def test_ctrl_c_in_another_command_ends_it_without_a_traceback(
    workspace: Path, start: Callable[..., Session]
) -> None:
    session = start(workspace, sys.executable, "-c", BETWEEN_PROGRAMS, "status")
    session.assert_died_of_ctrl_c()
    assert session.screen.strip() == ""


# What a program sees that uses one client for several calls.
ONE_CLIENT = """
import asyncio, pathlib, sys
from gwz import Client
from gwz.errors import GwzError
async def main():
    async with Client(root=".") as client:
        try:
            await client.commit(message="work")
        except GwzError as error:
            print(error.code)
        pathlib.Path("repos/lib/.git/hooks/pre-commit").unlink()
        await client.commit(message="work")
        client.bridge.cancel()
        await client.tag(name="v1")
asyncio.run(main())
"""


def test_a_client_goes_on_after_a_ctrl_c_ended_one_of_its_calls(
    workspace: Path, start: Callable[..., Session]
) -> None:
    repo = workspace / "repos/lib"
    before = git(repo, "rev-parse", "HEAD")
    session = start(workspace, sys.executable, "-c", ONE_CLIENT)
    eventually("the hook runs", (repo / "ready").exists)
    session.press_ctrl_c()
    session.wait_for_end()
    assert session.status == 0, session.screen
    assert "Cancelled" in session.screen
    assert git(repo, "rev-parse", "HEAD") != before
    assert git(repo, "tag") == "v1"


@pytest.fixture
def silent(workspace: Path, core_process: str) -> Iterator[socket.socket]:
    """The remote of the second member, which never answers."""
    with socket.create_server(("127.0.0.1", 0)) as server:
        server.settimeout(LONG)
        url = f"http://127.0.0.1:{server.getsockname()[1]}/lib"
        lib = workspace / "repos/lib"
        git(lib, "remote", "add", "origin", url)
        asyncio.run(native_client(workspace).repo_sync("repos/lib"))
        yield server


def asked(server: socket.socket) -> socket.socket:
    """The connection on which gwz has asked for something."""
    connection, _ = server.accept()
    connection.settimeout(LONG)
    assert connection.recv(1)
    return connection


def test_ctrl_c_in_a_fetch_ends_it_with_a_report(
    workspace: Path, silent: socket.socket, start: Callable[..., Session]
) -> None:
    session = start(workspace, *GWZ, "--ssh-timeout", "0", "fetch", "--jobs", "1")
    with asked(silent):
        session.press_ctrl_c()
        session.assert_died_of_ctrl_c()
    assert "Cancelled" in session.screen, session.screen
    assert "Traceback" not in session.screen


@pytest.mark.parametrize("how", ["the bridge", "asyncio"])
def test_a_program_ends_a_fetch_and_goes_on(
    workspace: Path, silent: socket.socket, how: str
) -> None:
    async def main() -> None:
        async with native_client(workspace) as client:
            fetch = asyncio.create_task(client.fetch())
            other = asyncio.create_task(client.fetch(targets=["repos/lib"]))
            connections = [await asyncio.to_thread(asked, silent) for _ in range(2)]
            if how == "asyncio":
                fetch.cancel()
            else:
                assert client.bridge.cancel()
            # The server is as silent as before.
            if how == "asyncio":
                with pytest.raises(asyncio.CancelledError):
                    await fetch
                assert not other.done()
                for connection in connections:
                    with contextlib.suppress(OSError):
                        connection.sendall(b"HTTP/1.1 404 No\r\nContent-Length: 0\r\n\r\n")
            else:
                assert "cancelled" in await report(fetch)
            # Only a cancel of the bridge is for all.
            assert ("cancelled" in await report(other)) == (how == "the bridge")
            assert not client.bridge.cancel()
            for connection in connections:
                connection.close()
            await client.ls()

    async def report(call: asyncio.Task[object]) -> str:
        with pytest.raises(GwzOperationError) as error:
            await call
        return str(error.value.member_errors)

    asyncio.run(main())


@pytest.mark.parametrize("how", ["the bridge", "asyncio", "the bridge, then asyncio"])
def test_a_program_ends_a_submitted_fetch(
    workspace: Path, silent: socket.socket, how: str
) -> None:
    async def main() -> None:
        async with native_client(workspace) as client:

            async def listen() -> None:
                async for _ in client.fetch_stream():
                    pass

            fetch = asyncio.create_task(listen())
            connection = await asyncio.to_thread(asked, silent)
            if how.startswith("the bridge"):
                assert client.bridge.cancel()
            if how.endswith("asyncio"):
                fetch.cancel()
            if how.endswith("asyncio"):
                with pytest.raises(asyncio.CancelledError):
                    await fetch
            else:
                with pytest.raises(GwzOperationError) as error:
                    await fetch
                assert "cancelled" in str(error.value.member_errors)
            connection.close()
            assert not client.bridge.cancel()

    asyncio.run(main())


def refused_address() -> str:
    """One where nothing listens."""
    with socket.create_server(("127.0.0.1", 0)) as server:
        return f"http://127.0.0.1:{server.getsockname()[1]}/lib"


@pytest.mark.parametrize("cancelled", [True, False])
@pytest.mark.parametrize("method", ["pull", "clone"])
def test_a_submitted_operation_that_ends_with_an_error_keeps_its_code(
    workspace: Path, silent: socket.socket, method: str, cancelled: bool
) -> None:
    async def main() -> None:
        async with native_client(workspace) as client:
            url = f"http://127.0.0.1:{silent.getsockname()[1]}/lib"
            if not cancelled:
                url = refused_address()
            # Of the root itself, which has no row.
            git(workspace, "add", "-A")
            git(workspace, "commit", "-m", "first")
            git(workspace, "remote", "add", "origin", url)
            git(workspace, "config", "branch.main.remote", "origin")
            git(workspace, "config", "branch.main.merge", "refs/heads/main")

            async def listen() -> None:
                if method == "pull":
                    events = client.pull_head_stream(targets=["@root"])
                else:
                    events = client.clone_workspace_stream(url, workspace.parent / "copy")
                async for _ in events:
                    pass

            work = asyncio.create_task(listen())
            if cancelled:
                connection = await asyncio.to_thread(asked, silent)
                assert client.bridge.cancel()
                assert not client.bridge.cancel(), "it is told once"
                connection.close()
            with pytest.raises(GwzOperationError) as error:
                await work
            code = "cancelled" if cancelled else "remote_unreachable"
            assert [item.code.name for item in error.value.member_errors] == [code]
            assert "RuntimeError" not in str(error.value.member_errors)

    asyncio.run(main())


@pytest.mark.parametrize("command", [["clone"], ["repo", "clone"]])
def test_ctrl_c_in_a_clone_says_that_it_was_cancelled(
    workspace: Path, silent: socket.socket, start: Callable[..., Session], command: list[str]
) -> None:
    url = f"http://127.0.0.1:{silent.getsockname()[1]}/lib"
    session = start(workspace, *GWZ, *command, url, "copy")
    with asked(silent):
        session.press_ctrl_c()
        session.assert_died_of_ctrl_c()
    assert "gwz: Cancelled: the operation was cancelled" in session.screen


def test_an_operation_nobody_follows_is_not_counted_as_running_once_its_result_is_read(
    workspace: Path,
) -> None:
    async def main() -> None:
        async with native_client(workspace) as client:
            accepted = await client.bridge.submit(
                "fetch", "FetchRequest", "FetchResponse", FetchRequest(meta=client.meta())
            )
            await client.bridge.operation_result(accepted.response.meta.operation_id)
            assert not client.bridge._running

    asyncio.run(main())
