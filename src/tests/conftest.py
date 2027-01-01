"""What holds for every test."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest


@pytest.fixture(scope="session", autouse=True)
def no_test_uses_the_users_home(tmp_path_factory: pytest.TempPathFactory) -> Iterator[None]:
    """A command that reaches a server over HTTP writes its settings into the home folder."""
    home = tmp_path_factory.mktemp("home")
    with pytest.MonkeyPatch.context() as patch:
        # Some tests build `gwz`, and the tools for it are in the user's home.
        for name, folder in (("CARGO_HOME", ".cargo"), ("RUSTUP_HOME", ".rustup")):
            patch.setenv(name, os.environ.get(name) or str(Path.home() / folder))
        for name in ("HOME", "USERPROFILE"):
            patch.setenv(name, str(home))
        yield


@pytest.fixture(params=["inside", "child"])
def core_process(request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    """Where the core runs in a command that reaches remotes, as the user's settings have it."""
    home = tmp_path / "home"
    (home / ".gwz.conf").mkdir(parents=True)
    (home / ".gwz.conf" / "config").write_text(f"[core]\n\tprocess = {request.param}\n")
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(home))
    return request.param
