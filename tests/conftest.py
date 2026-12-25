"""
Shared test setup.

WHAT IS UNDER TEST
    Nothing directly; this file provides the offline guard and helpers used
    by every test file.

HOW IT WORKS
    * pytest_configure() runs once before any test. It replaces Python's
      socket connect and DNS functions with ones that raise, so any attempt
      by scrubber code (or a library it calls from Python) to reach the
      network fails the test that made it. The one thing still allowed is
      this computer's own loopback address (127.0.0.1, ::1, "localhost"),
      which the local page's tests (test_ui.py) need to talk to the page.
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


LOOPBACK = {"127.0.0.1", "::1", "localhost"}


def _host_of(address) -> str:
    """The host part of a socket address ("127.0.0.1" from ("127.0.0.1", 80))."""
    return address[0] if isinstance(address, tuple) and address else str(address)


def _guard(real, address_of):
    """Wrap a socket function so it only works for loopback addresses."""

    def guarded(*args, **kwargs):
        if _host_of(address_of(args)) not in LOOPBACK:
            raise NetworkBlocked("network access attempted during tests")
        return real(*args, **kwargs)

    return guarded


def pytest_configure(config):
    # Block every way Python code opens a connection or looks up a host
    # name, except to this computer's own loopback address.
    socket.socket.connect = _guard(socket.socket.connect, lambda a: a[1])
    socket.socket.connect_ex = _guard(socket.socket.connect_ex, lambda a: a[1])
    socket.create_connection = _guard(socket.create_connection, lambda a: a[0])
    socket.getaddrinfo = _guard(socket.getaddrinfo, lambda a: (a[0],))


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


SAMPLE_ROWS = [("000012345", "ACCT1"), ("000023456", "ACCT2"), ("000034567", "ACCT3")]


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


def approve(scrubber) -> list:
    """Approve what a scrub just suspected, as the owner would; return the numbers.

    Every likely account found by its context gets the next ID, in reading
    order, in the scrubber's own dictionary (nothing is saved). So a test can
    scrub, approve, and scrub again.
    """
    numbers = [s.original for s in scrubber.take_suspects()
               if s.reason in ("column", "label", "list")]
    for number in numbers:
        scrubber.dictionary.id_for(number)
    return numbers


def approve_found(inputs, settings) -> list:
    """Approve what whole runs suspect, and save it in the dictionary file.

    Returns the numbers in the order they were added. Repeats, because an
    account that becomes known can make its neighbour a list entry. The output
    goes to a throwaway folder: a file name can hold a number, and its copy
    would stay behind under that name.
    """
    import tempfile
    from dataclasses import replace

    from scrubber.dictionary import AccountDictionary
    from scrubber.run import run_scrub

    approved = []
    for _ in range(5):
        with tempfile.TemporaryDirectory() as folder:
            result = run_scrub(list(inputs), replace(settings, output_folder=Path(folder) / "out"))
        found = [s.number for s in result.suspects if s.reason in ("column", "label", "list")]
        if not found:
            break
        dictionary = AccountDictionary.load(settings.dictionary)
        for number in found:
            dictionary.id_for(number)
        dictionary.save(backup=False)
        approved += found
    return approved


def draw_table(page, rows, columns, top: float = 80, align: str = "", size: float = 10,
               pitch: float = 18) -> None:
    """Draw rows of text on a PDF page, each cell at its column's position.

    rows     lists of cell texts; "" leaves that cell empty
    columns  the x position of each column's left edge, right edge or middle
    top      baseline of the first row; pitch is the step to the next one
    align    one letter per column: l (default), r or c
    """
    import pymupdf

    for row_number, row in enumerate(rows):
        for column, text in enumerate(row):
            width = pymupdf.get_text_length(text, fontsize=size)
            side = align[column] if align else "l"
            left = columns[column] - {"l": 0, "r": width, "c": width / 2}[side]
            if text:
                page.insert_text((left, top + pitch * row_number), text, fontsize=size)


def zip_text(path: Path) -> str:
    """All XML text inside a zip-based Office file (.docx/.xlsx), joined.

    Used to prove an original value is gone from EVERY part of the file, not
    just from the parts a library shows.
    """
    import zipfile

    with zipfile.ZipFile(path) as archive:
        return "\n".join(archive.read(n).decode("utf-8", "replace") for n in archive.namelist())
