"""
Shared test setup.

WHAT IS UNDER TEST
    Nothing directly; this file provides the offline guard and helpers used
    by every test file.

HOW IT WORKS
    * pytest_configure() runs once before any test. It replaces Python's
      socket connect and DNS functions with ones that raise, so any attempt
      by scrubber code (or a library it calls from Python) to reach the
      network fails the test that made it.
    * Sample files are always created in pytest's tmp_path folder, which
      pytest deletes for us. No real data is ever committed.
    * Every SSN and account number in the tests is made up. The SSN
      078-05-1120 is the well-known 'wallet card' number from a 1938
      advertisement, which the SSA voided long ago.
"""

from __future__ import annotations

import socket
from pathlib import Path

import pytest


class NetworkBlocked(RuntimeError):
    """Raised when code under test tries to use the network."""


def _blocked(*_args, **_kwargs):
    raise NetworkBlocked("network access attempted during tests")


def pytest_configure(config):
    # Block every way Python code opens a connection or looks up a host name.
    socket.socket.connect = _blocked
    socket.socket.connect_ex = _blocked
    socket.create_connection = _blocked
    socket.getaddrinfo = _blocked


@pytest.fixture
def settings_file(tmp_path: Path):
    """Return a function that writes a settings.ini with the given text."""

    def write(text: str = "", name: str = "settings.ini") -> Path:
        path = tmp_path / name
        path.write_text(text, encoding="utf-8")
        return path

    return write
