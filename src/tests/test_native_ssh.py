"""Remotes over SSH through the API, from a throwaway `sshd` on loopback."""

from __future__ import annotations

import asyncio
import getpass
import json
import os
import socket
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from gwz import cli
from native_helpers import create_git_repo, git, native_client
from test_native_host import FORK

SSHD = "/usr/sbin/sshd"


class Server:
    """Starts an `sshd` for each connection, and knows how many there were."""

    def __init__(self, config: Path) -> None:
        self.config = config
        self.sessions: list[subprocess.Popen] = []
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.port = self.listener.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self) -> None:
        while True:
            try:
                stream, _ = self.listener.accept()
            except OSError:
                return
            with stream:
                command = [SSHD, "-i", "-f", str(self.config)]
                self.sessions.append(
                    subprocess.Popen(command, stdin=stream, stdout=stream, stderr=subprocess.DEVNULL)
                )

    def close(self) -> None:
        self.listener.close()
        for session in self.sessions:
            session.kill()
            session.wait()


@pytest.fixture
def remote(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, core_process: str):
    """A server for `tmp_path`, with its key as `~/key`, and the URL of a repository there."""
    if not Path(SSHD).exists():
        pytest.skip(f"{SSHD} is missing")
    home = tmp_path / "home"
    (home / ".ssh").mkdir(parents=True)
    for path in (home / "key", tmp_path / "host"):
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(path)], check=True)
    config = tmp_path / "sshd_config"
    config.write_text(
        f"HostKey {tmp_path / 'host'}\nAuthorizedKeysFile {home / 'key.pub'}\nUsePAM no\nStrictModes no\n"
        "PasswordAuthentication no\nKbdInteractiveAuthentication no\nPidFile none\n"
    )
    for name in ("SSH_AUTH_SOCK", "XDG_CONFIG_HOME"):
        monkeypatch.delenv(name, raising=False)
    for name, value in (("HOME", str(home)), ("USERPROFILE", str(home)), ("GIT_CONFIG_NOSYSTEM", "1")):
        monkeypatch.setenv(name, value)
    server = Server(config)
    kind, key, *_ = (tmp_path / "host.pub").read_text().split()
    (home / ".ssh" / "known_hosts").write_text(f"[127.0.0.1]:{server.port} {kind} {key}\n")
    create_git_repo(tmp_path / "app")
    yield server, f"ssh://{getpass.getuser()}@127.0.0.1:{server.port}{tmp_path / 'app'}"
    server.close()


def test_operations_reach_remotes_over_ssh_and_share_connections_until_the_end(
    tmp_path: Path, remote, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from gwz.protocol.generated import TransportOptions

    server, url = remote
    root = tmp_path / "workspace"
    root.mkdir()
    client = native_client(root)
    asyncio.run(client.create_workspace(workspace_id="ws_ssh"))
    # `~/` is the home folder whose known_hosts counts.
    key = TransportOptions(default_identity="~/key", remote_identities=[], url_scheme=None)
    for name in ("one", "two"):
        asyncio.run(client.clone_repo_member(url, f"repos/{name}", transport=key))
    clones = len(server.sessions)

    response = asyncio.run(
        client.tag(op="list", remote="origin", targets=["repos/one", "repos/two"], transport=key)
    )
    calls = [row.connection for row in response.response.meta.transport]
    opened = len(server.sessions) - clones
    assert len(calls) >= 2 and sum(not call.reused for call in calls) == opened
    assert any(call.reused for call in calls)
    assert any(session.poll() is None for session in server.sessions)
    asyncio.run(client.bridge.close())
    assert all(session.wait(timeout=10) is not None for session in server.sessions)

    monkeypatch.chdir(root)
    command = ["--identity", "~/key", "--json", "tag", "--list", "--remote", "origin"]
    before = len(server.sessions)
    for verbose in (False, True):
        capsys.readouterr()
        assert cli.main(["--verbose", *command] if verbose else command) == 0
        output = capsys.readouterr().out
        rows = json.loads(output)["response"]["meta"]["transport"]
        assert [row["connection"] is not None for row in rows] == [verbose] * len(calls)
        assert str(server.port) not in output
    assert len(server.sessions) > before


def test_a_server_that_nobody_has_accepted_is_refused_with_what_to_do(tmp_path: Path, remote) -> None:
    from gwz.errors import GwzError

    server, url = remote
    (Path(os.environ["HOME"]) / ".ssh" / "known_hosts").unlink()
    root = tmp_path / "workspace"
    root.mkdir()
    client = native_client(root)
    asyncio.run(client.create_workspace(workspace_id="ws_ssh"))
    with pytest.raises(GwzError) as caught:
        asyncio.run(client.clone_repo_member(url, "repos/app"))
    assert f"ssh -T -p {server.port} " in str(caught.value)
    assert getattr(caught.value, "code", None) == "ServerIdentityRefused"


@pytest.mark.parametrize("keep", [True, False])
def test_a_later_operation_uses_a_connection_only_if_it_may(tmp_path: Path, remote, keep: bool) -> None:
    from gwz import Client
    from gwz.errors import GwzError
    from gwz.protocol.generated import TransportOptions

    server, url = remote
    root = tmp_path / "workspace"
    root.mkdir()
    key = TransportOptions(default_identity="~/key", remote_identities=[], url_scheme=None)

    async def main() -> None:
        async with Client(root=root, keep_connections=keep) as client:
            await client.create_workspace(workspace_id="ws_ssh")
            await client.clone_repo_member(url, "repos/one", transport=key)
            opened = len(server.sessions)
            await client.fetch(targets=["repos/one"], transport=key)
            assert (len(server.sessions) == opened) == keep
            if keep:
                assert any(session.poll() is None for session in server.sessions)
            else:
                assert all(session.wait(timeout=10) is not None for session in server.sessions)
            # The user no longer trusts the server.
            (Path(os.environ["HOME"]) / ".ssh" / "known_hosts").write_text("")
            with pytest.raises(GwzError) as caught:
                await client.fetch(targets=["repos/one"], transport=key)
            assert "known_hosts" in str(caught.value.member_errors)  # type: ignore[attr-defined]

    asyncio.run(main())
    assert all(session.wait(timeout=10) is not None for session in server.sessions)


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no fork")
def test_a_child_after_a_fork_leaves_the_connections_of_its_parent_alone(tmp_path: Path, remote) -> None:
    from gwz.protocol.generated import TransportOptions

    server, url = remote
    root = tmp_path / "workspace"
    root.mkdir()
    key = TransportOptions(default_identity="~/key", remote_identities=[], url_scheme=None)
    client = native_client(root)
    asyncio.run(client.create_workspace(workspace_id="ws_ssh"))
    asyncio.run(client.clone_repo_member(url, "repos/one", transport=key))
    before = len(server.sessions)
    program = [sys.executable, "-W", "ignore", "-c", FORK, str(root), "~/key"]
    ended = subprocess.run(program, capture_output=True, text=True, timeout=120)
    assert (ended.returncode, ended.stderr) == (0, "")
    # One of the parent, and one of the child that used the client.
    assert len(server.sessions) - before == 2
