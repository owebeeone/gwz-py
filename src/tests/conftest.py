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
