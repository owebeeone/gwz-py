"""Remotes over HTTP through the API, from Git's own `git http-backend` on loopback."""

from __future__ import annotations

import asyncio
import base64
import os
import subprocess
import sys
import threading
import warnings
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from native_helpers import commit_file, create_git_repo, git, native_client

SIGN_IN = "Basic " + base64.b64encode(b"me:s3cret").decode()


class Handler(BaseHTTPRequestHandler):
    """Lets nobody in without the sign-in, and hands the rest to `git http-backend`."""

    protocol_version = "HTTP/1.1"
    folder: Path

    def log_message(self, *_: object) -> None:
        pass

    def body(self) -> bytes:
        if self.headers.get("Transfer-Encoding") != "chunked":
            return self.rfile.read(int(self.headers.get("Content-Length") or 0))
        parts = []
        while size := int(self.rfile.readline(), 16):
            parts.append(self.rfile.read(size))
            self.rfile.readline()
        self.rfile.readline()
        return b"".join(parts)

    def do_GET(self) -> None:
        sent = self.body()
        if self.headers.get("Authorization") != SIGN_IN:
            self.answer(401, [("WWW-Authenticate", 'Basic realm="test"')], b"")
            return
        path, _, query = self.path.partition("?")
        environment = {
            **os.environ,
            "GIT_PROJECT_ROOT": str(self.folder),
            "GIT_HTTP_EXPORT_ALL": "1",
            "REMOTE_USER": "me",
            "REQUEST_METHOD": self.command,
            "PATH_INFO": path,
            "QUERY_STRING": query,
            "CONTENT_TYPE": self.headers.get("Content-Type", ""),
            "CONTENT_LENGTH": str(len(sent)),
        }
        ran = subprocess.run(
            ["git", "http-backend"], input=sent, stdout=subprocess.PIPE, env=environment, check=True
        )
        head, _, body = ran.stdout.partition(b"\r\n\r\n")
        headers = [tuple(line.split(": ", 1)) for line in head.decode().split("\r\n")]
        status = next((int(value.split()[0]) for name, value in headers if name == "Status"), 200)
        self.answer(status, [pair for pair in headers if pair[0] != "Status"], body)

    do_POST = do_GET

    def answer(self, status: int, headers: list, body: bytes) -> None:
        self.send_response(status)
        for name, value in [*headers, ("Content-Length", str(len(body)))]:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture
def server(tmp_path: Path, core_process: str):
    handler = type("Here", (Handler,), {"folder": tmp_path / "served"})
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as running:
        running.daemon_threads = True
        threading.Thread(target=running.serve_forever, daemon=True).start()
        yield f"127.0.0.1:{running.server_address[1]}"
        running.shutdown()


def test_a_repository_is_cloned_pulled_and_pushed_over_http(tmp_path: Path, server: str) -> None:
    create_git_repo(tmp_path / "app")
    served = tmp_path / "served" / "app.git"
    git(tmp_path, "clone", "-q", "--bare", str(tmp_path / "app"), str(served))
    git(served, "config", "http.receivepack", "true")
    root = tmp_path / "workspace"
    root.mkdir()
    client = native_client(root)
    member = root / "repos" / "app"
    asyncio.run(client.create_workspace(workspace_id="ws_http"))

    with warnings.catch_warnings(record=True) as given:
        warnings.simplefilter("always")
        asyncio.run(client.clone_repo_member(f"http://me:s3cret@{server}/app.git", "repos/app"))
    texts = [str(warning.message) for warning in given if warning.category is UserWarning]
    assert len(texts) == 1 and texts[0].startswith(f"http://{server} is not encrypted"), texts
    assert git(member, "rev-parse", "HEAD") == git(served, "rev-parse", "HEAD")

    commit_file(member, "new.txt", "new\n", "new")
    asyncio.run(client.push(targets=["repos/app"]))
    assert git(member, "rev-parse", "HEAD") == git(served, "rev-parse", "HEAD")


def test_the_child_is_this_python(
    tmp_path: Path, server: str, core_process: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One that cannot be started fails the call, and only where there is to be a child."""
    from gwz.errors import GwzError

    monkeypatch.setattr(sys, "_base_executable", str(tmp_path / "python-nowhere"))
    root = tmp_path / "workspace"
    root.mkdir()
    client = native_client(root)
    asyncio.run(client.create_workspace(workspace_id="ws_http"))
    with pytest.raises(GwzError) as caught:
        asyncio.run(client.clone_repo_member(f"http://me:wrong@{server}/app.git", "repos/app"))
    code = {"inside": "SignInRefused", "child": "InternalError"}[core_process]
    assert getattr(caught.value, "code", None) == code


@pytest.mark.parametrize("frozen", [False, True])
def test_a_program_with_python_built_in_is_never_started_as_the_core(
    tmp_path: Path, server: str, core_process: str, monkeypatch: pytest.MonkeyPatch, frozen: bool
) -> None:
    from gwz.errors import GwzError

    started = tmp_path / "started"
    program = tmp_path / ("python" if frozen else "app")
    program.write_text(f"#!/bin/sh\necho started >> '{started}'\n")
    program.chmod(0o755)
    monkeypatch.setattr(sys, "_base_executable", str(program))
    if frozen:
        monkeypatch.setattr(sys, "frozen", True, raising=False)
    root = tmp_path / "workspace"
    root.mkdir()
    client = native_client(root)
    asyncio.run(client.create_workspace(workspace_id="ws_http"))
    with pytest.raises(GwzError) as caught:
        asyncio.run(client.clone_repo_member(f"http://me:wrong@{server}/app.git", "repos/app"))
    assert ("core.process to inside" in str(caught.value)) == (core_process == "child")
    assert not started.exists()


def test_a_refused_sign_in_is_told_as_one(tmp_path: Path, server: str) -> None:
    from gwz.errors import GwzError

    root = tmp_path / "workspace"
    root.mkdir()
    client = native_client(root)
    asyncio.run(client.create_workspace(workspace_id="ws_http"))
    with warnings.catch_warnings():
        # The warning as an error does not stop the call.
        warnings.simplefilter("error")
        with pytest.raises(GwzError) as caught:
            asyncio.run(client.clone_repo_member(f"http://me:wrong@{server}/app.git", "repos/app"))
    assert getattr(caught.value, "code", None) == "SignInRefused"
    assert "wrong" not in str(caught.value)
