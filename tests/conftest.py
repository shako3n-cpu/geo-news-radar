"""Shared test setup."""

import logging
import os
from collections.abc import Iterator
from pathlib import Path

import pytest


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
