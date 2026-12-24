"""Shared test setup."""

import logging
import os
import socket
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest


@pytest.fixture(autouse=True)
def no_internet(monkeypatch: pytest.MonkeyPatch) -> None:
    """A test that forgets to replace the network fails here, and nothing leaves the computer."""
    real_connect, real_look_up = socket.socket.connect, socket.getaddrinfo

    def connect(self: socket.socket, address: tuple[str, int]) -> None:
        if address[0] not in ("127.0.0.1", "::1"):
            raise AssertionError("a test tried to use the internet")
        real_connect(self, address)

    def look_up(host: Any, *args: Any, **options: Any) -> Any:
        if host == "127.0.0.1":
            return real_look_up(host, *args, **options)
        raise AssertionError(f"a test tried to use the internet: {host!r}")

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket, "getaddrinfo", look_up)


@pytest.fixture(autouse=True)
def clean_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Run each test in an empty folder, so a real .env file is never read."""
    monkeypatch.chdir(tmp_path)
    for name in list(os.environ):
        if name.upper().startswith("RADAR_"):
            monkeypatch.delenv(name)

    # setup_logging() changes the global log handlers, so put them back afterwards.
    root = logging.getLogger()
    old_handlers, old_level = root.handlers[:], root.level
    yield
    root.handlers[:] = old_handlers
    root.setLevel(old_level)
