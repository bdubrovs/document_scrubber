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


def write_dictionary(path: Path, rows, headers=("Account Number", "Account ID")) -> Path:
    """Write an Excel account dictionary.

    rows is a list of (number, id) tuples. A number given as str is stored as
    text (keeps leading zeros); given as int it is stored as a number, the way
    Excel often stores pasted account numbers.
    """
    import openpyxl

    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.append(list(headers))
    for row in rows:
        sheet.append(list(row))
    path.parent.mkdir(parents=True, exist_ok=True)
    workbook.save(path)
    return path


def read_dictionary(path: Path):
    """Return the dictionary's data rows as a list of (number, id) tuples."""
    import openpyxl

    workbook = openpyxl.load_workbook(path)
    rows = [tuple(r) for r in workbook.worksheets[0].iter_rows(min_row=2, values_only=True)]
    workbook.close()
    return rows


SAMPLE_ROWS = [("000012345", "ACC001"), ("000023456", "ACC002"), ("000034567", "ACC003")]


@pytest.fixture
def dictionary_path(tmp_path: Path) -> Path:
    """A dictionary file holding the three sample rows from the user's example."""
    return write_dictionary(tmp_path / "accounts.xlsx", SAMPLE_ROWS)


@pytest.fixture
def make_settings(tmp_path: Path, dictionary_path: Path):
    """Return a function building Settings (defaults + keyword overrides).

    The dictionary points at the sample dictionary and output goes to
    tmp_path/out, unless overridden.
    """
    from dataclasses import replace

    from scrubber.settings import load_settings

    def build(**changes):
        ini = tmp_path / "test-settings.ini"
        ini.write_text("", encoding="utf-8")
        settings = load_settings(ini)
        settings = replace(settings, dictionary=dictionary_path, output_folder=tmp_path / "out")
        return replace(settings, **changes)

    return build


def zip_text(path: Path) -> str:
    """All XML text inside a zip-based Office file (.docx/.xlsx), joined.

    Used to prove an original value is gone from EVERY part of the file, not
    just from the parts a library shows.
    """
    import zipfile

    with zipfile.ZipFile(path) as archive:
        return "\n".join(archive.read(n).decode("utf-8", "replace") for n in archive.namelist())
