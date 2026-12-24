"""
WHAT IS UNDER TEST
    scrubber/handlers/csv_handler.py: CSV round trips.

HOW IT WORKS
    Each test writes a CSV into tmp_path, scrubs it into another file with a
    TextScrubber built from the sample dictionary, then reads the output back
    and checks values, encoding, delimiter and line endings. The source file's
    bytes are compared before and after to prove it was never modified.
"""

from __future__ import annotations

import csv
import io

import pytest

from scrubber.dictionary import AccountDictionary
from scrubber.handlers.csv_handler import (
    _column_name,
    _detect_dialect,
    _most_regular_dialect,
    scrub_csv,
)
from scrubber.scrub import TextScrubber
from tests.conftest import approve


@pytest.fixture
def scrubber(make_settings, dictionary_path):
    return TextScrubber(make_settings(), AccountDictionary.load(dictionary_path))


def run(tmp_path, scrubber, data: bytes):
    """Write data as in.csv, scrub to out.csv; return (out bytes, result)."""
    source, target = tmp_path / "in.csv", tmp_path / "out.csv"
    source.write_bytes(data)
    result = scrub_csv(source, target, scrubber)
    assert source.read_bytes() == data  # original never modified
    return target.read_bytes(), result


def run_approved(tmp_path, scrubber, source):
    """Run, approve the accounts it lists, and run again; return that result."""
    run(tmp_path, scrubber, source)
    approve(scrubber)
    return run(tmp_path, scrubber, source)


# Scenario: a typical export with account, SSN and free-text columns.
# Protects: header hints, free-text detection, untouched other columns, and
# correct locations in the report.
# A failure means sensitive CSV values survive or other data is damaged.
def test_basic_round_trip(tmp_path, scrubber):
    data = (b"Name,Account Number,SSN,Notes,Phone\n"
            b"Ann,000012345,078051120,\"Paid, acct 87654321\",555-123-4567\n"
            b"Bob,12345678,123-45-6789,none,555-765-4321\n")
    out, result = run_approved(tmp_path, scrubber, data)
    rows = list(csv.reader(io.StringIO(out.decode())))
    assert rows[0] == ["Name", "Account Number", "SSN", "Notes", "Phone"]
    assert rows[1] == ["Ann", "ACCT1", "XXX-XX-XXXX", "Paid, acct ACCT4", "555-123-4567"]
    assert rows[2] == ["Bob", "ACCT5", "XXX-XX-XXXX", "none", "555-765-4321"]
    locations = [r.location for r in result.replacements]
    assert locations[0] == "row 2, column B (Account Number)"
    assert len(result.replacements) == 5


# Scenario: semicolon-delimited file with Windows line endings and a BOM.
# Protects: delimiter, line endings and byte-order mark are kept.
# A failure means Excel opens the output as one column or garbled.
def test_semicolon_crlf_bom(tmp_path, scrubber):
    data = "﻿Account;Name\r\n000012345;Zoë\r\n".encode("utf-8")
    out, _ = run(tmp_path, scrubber, data)
    assert out == "﻿Account;Name\r\nACCT1;Zoë\r\n".encode("utf-8")


# Scenario: a Windows-1252 file with accented characters.
# Protects: non-UTF-8 files are read and written in their own encoding.
# A failure means accented names turn into garbage.
def test_cp1252_kept(tmp_path, scrubber):
    data = "Name,Acct\nJosé,000023456\n".encode("cp1252")
    out, _ = run(tmp_path, scrubber, data)
    assert out.decode("cp1252") == "Name,Acct\nJosé,ACCT2\n"


# Scenario: bytes that are not valid UTF-8 or Windows-1252.
# Protects: Latin-1 fallback always reads the file.
# A failure means a crash on unusual encodings.
def test_latin1_fallback(tmp_path, scrubber):
    data = b"Acct,X\n000012345,\x81\n"
    out, _ = run(tmp_path, scrubber, data)
    assert out == b"Acct,X\nACCT1,\x81\n"


# Scenario: an empty file and a header-only file.
# Protects: edge files don't crash and come out unchanged.
# A failure means one odd file aborts the handler.
@pytest.mark.parametrize("data", [b"", b"Account Number,SSN\n"])
def test_empty_files(tmp_path, scrubber, data):
    out, result = run(tmp_path, scrubber, data)
    assert out == data and result.replacements == []


# Scenario: rows longer than the header row.
# Protects: extra cells are still scrubbed (no header hint).
# A failure means data past the last header is skipped or crashes.
def test_ragged_rows(tmp_path, scrubber):
    out, _ = run(tmp_path, scrubber, b"A\n1,SSN 123-45-6789\n")
    assert out == b"A\n1,SSN XXX-XX-XXXX\n"


# Scenario: column letters past Z.
# Protects: report locations are right for wide sheets.
# A failure means the report points at the wrong column.
def test_column_names():
    assert [_column_name(i) for i in (0, 25, 26, 27, 701, 702)] == ["A", "Z", "AA", "AB", "ZZ", "AAA"]


# Scenario: a CSV saved as UTF-16 (Excel's "Unicode text") or UTF-32, and
# one with NUL bytes but no byte-order mark.
# Protects: UTF-16/32 files are decoded and scrubbed, keeping the encoding;
# unknown NUL-filled files are refused rather than passed through.
# A failure means every number in a UTF-16 file is invisible to the scrubber.
@pytest.mark.parametrize("encoding", ["utf-16", "utf-16-be", "utf-32"])
def test_utf16_and_utf32(tmp_path, scrubber, encoding):
    text = "name,ssn\nA,123-45-6789\n"
    data = text.encode(encoding)
    if encoding == "utf-16-be":
        data = b"\xfe\xff" + data
    source, target = tmp_path / "in.csv", tmp_path / "out.csv"
    source.write_bytes(data)
    result = scrub_csv(source, target, scrubber)
    assert len(result.replacements) == 1
    decoded = target.read_bytes().decode("utf-32" if encoding == "utf-32" else "utf-16")
    assert "123-45-6789" not in decoded and "XXX-XX-XXXX" in decoded


# Scenario: NUL bytes with no byte-order mark, and a broken UTF-16 file.
# Protects: both are refused with a clear message.
# A failure means unreadable text is copied unscrubbed.
@pytest.mark.parametrize("data, message", [
    ("A,123-45-6789".encode("utf-16-le"), "NUL bytes"),
    (b"\xff\xfe\x00\xd8", "isn't valid UTF-16"),
])
def test_unreadable_encodings_refused(tmp_path, scrubber, data, message):
    source = tmp_path / "in.csv"
    source.write_bytes(data)
    with pytest.raises(ValueError, match=message):
        scrub_csv(source, tmp_path / "out.csv", scrubber)


# Scenario: semicolon, tab and pipe files with two plain title lines and an
# empty line above the header, and amounts written with a decimal comma.
# Protects: the file is split at its real delimiter, which the output keeps.
# A failure means such a file is read as one column (or split inside its
# amounts), so its account column is never recognised.
@pytest.mark.parametrize("delimiter", [";", "\t", "|"])
def test_separator_with_title_lines(tmp_path, scrubber, delimiter):
    table = [["Client", "Account Number", "Amount"], ["Ann", "000012345", "10,50"],
             ["Bob", "000023456", "11,50"], ["Cy", "000034567", "12,50"]]
    lines = ["First Example Bank", "Export of 2026-01-15", ""]
    lines += [delimiter.join(row) for row in table]
    text = "\n".join(lines) + "\n"
    assert _detect_dialect(text).delimiter == delimiter
    out, _ = run(tmp_path, scrubber, text.encode())
    expected = text
    for number, ident in (("000012345", "ACCT1"), ("000023456", "ACCT2"), ("000034567", "ACCT3")):
        expected = expected.replace(number, ident)
    assert out.decode() == expected


# Scenario: one line of plain text with no delimiter, and lines that commas
# and semicolons split equally well.
# Protects: a comma stays the default, and nothing is changed.
# A failure means odd files are rewritten with another delimiter.
@pytest.mark.parametrize("data", [b"Nothing to split here\n", b"a,b;c\n\nTitle\nd,e;f\n"])
def test_separator_fallback_default(tmp_path, scrubber, data):
    assert _most_regular_dialect(data.decode()).delimiter == ","
    out, result = run(tmp_path, scrubber, data)
    assert out == data and result.replacements == []


# Scenario: an export with two title rows and an empty row above its header.
# Protects: every account below the header is listed, with letters too, and
# replaced once approved;
# titles, header and amounts are unchanged; the report names the header.
# A failure means new account numbers in bank exports are missed.
def test_header_below_titles(tmp_path, scrubber):
    top = "First Example Bank,,\nExport of 2026-01-15,,\n,,\nClient,Account Number,Amount\n"
    data = top + "T0,000012345,10.50\nT1,9988001122,10.50\nT2,CD1122334,10.50\n"
    out, result = run_approved(tmp_path, scrubber, data.encode())
    assert out.decode() == top + "T0,ACCT1,10.50\nT1,ACCT4,10.50\nT2,ACCT5,10.50\n"
    assert [r.location for r in result.replacements] == [
        f"row {row}, column B (Account Number)" for row in (5, 6, 7)]


# Scenario: a title holding an account number, above the header, and a
# row-1 header cell holding one.
# Protects: titles and header cells are still scrubbed as text, header labels
# stay intact, and the report's locations never show an original number.
# A failure means a number in a title survives or is printed in the report.
@pytest.mark.parametrize("data, expected", [
    ("Statement for account 87654321\n\nClient,Account Number\nT0,9988001122\n",
     "Statement for account ACCT4\n\nClient,Account Number\nT0,ACCT5\n"),
    ("Client,Account 87654321\nT0,9988001122\n", "Client,Account ACCT4\nT0,ACCT5\n"),
])
def test_title_and_header_cells(tmp_path, scrubber, data, expected):
    out, result = run_approved(tmp_path, scrubber, data.encode())
    assert out.decode() == expected
    assert len(result.replacements) == 2
    assert not any("87654321" in r.location for r in result.replacements)
