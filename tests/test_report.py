"""
WHAT IS UNDER TEST
    scrubber/report.py: the printed report and the --report CSV.

HOW IT WORKS
    Builds FileReport objects by hand (no documents) and checks the text.
"""

from __future__ import annotations

import csv

import pytest

from scrubber.detectors import account_key
from scrubber.handlers import FileResult
from scrubber.report import (
    FileReport,
    clean,
    format_report,
    hide_numbers,
    safe_error,
    write_report_csv,
)
from scrubber.scrub import Replacement
from scrubber.suspects import Sighting, collect_suspects

RECORDS = [
    Replacement("account", "000012345", "ACCT1", "Sheet1!B4"),
    Replacement("account", "87654321", "ACCT4", "Sheet2!C9", new_id=True),
    Replacement("ssn", "078-05-1120", "XXX-XX-XXXX", "Sheet1!E4"),
]
REPORTS = [
    FileReport("statements.xlsx", FileResult(RECORDS, ["Sheet1!A2: formula changed; check that it still works"])),
    FileReport("clean.csv", FileResult()),
    FileReport("notes.pdf", FileResult(skipped="image-only PDF (needs OCR)")),
    FileReport("bad.docx", error="BadZipFile: File is not a zip file"),
]


def report(**kwargs):
    options = dict(header="Scrubbing 4 files", output_folder="out", show_originals=False)
    options.update(kwargs)
    return format_report(REPORTS, **options)


# Scenario: a mixed run printed with default (masked) settings.
# Protects: every change is listed with location, kind, masked original and
# replacement; skips, failures, warnings and totals are shown.
# A failure means the user can't see what was changed.
def test_masked_report_lists_everything():
    text = report(dictionary_note="Dictionary: 1 new row added to d.xlsx")
    assert "Sheet1!B4  account  ******345   -> ACCT1" in text
    assert "Sheet2!C9  account  *****321    -> ACCT4  (new, added to dictionary)" in text
    assert "Sheet1!E4  SSN      ***-**-1120 -> XXX-XX-XXXX" in text
    assert "  warning: Sheet1!A2: formula changed" in text
    assert "clean.csv\n  (nothing to scrub)" in text
    assert "notes.pdf   SKIPPED: image-only PDF (needs OCR)" in text
    assert "bad.docx   FAILED: BadZipFile: File is not a zip file" in text
    assert "Summary: 2 scrubbed, 1 skipped, 1 failed | 1 SSN, 2 account numbers (1 new ID added)" in text
    assert "Dictionary: 1 new row added to d.xlsx" in text
    assert text.endswith("Output: out")


# Scenario: default report.
# Protects: full originals never appear unless asked for.
# A failure means sensitive numbers leak to the screen and logs.
def test_no_full_originals_by_default():
    text = report()
    for r in RECORDS:
        assert r.original not in text
    assert "WARNING" not in text


# Scenario: --show-originals.
# Protects: full originals appear only on request, with a warning line.
# A failure means the option doesn't work or warns nobody.
def test_show_originals():
    text = report(show_originals=True)
    assert "WARNING: full original numbers are shown" in text
    assert "000012345   -> ACCT1" in text and "078-05-1120 -> XXX-XX-XXXX" in text


# Scenario: --quiet.
# Protects: only failures and the summary are printed.
# A failure means quiet mode still prints every change.
def test_quiet():
    text = report(quiet=True)
    assert "ACCT1" not in text and "statements.xlsx" not in text
    assert "bad.docx   FAILED" in text and "Summary:" in text


# Scenario: names and errors holding control characters and digits.
# Protects: terminal escape codes are neutralised; error digits are blanked.
# A failure means a crafted file name could control the terminal, or an
# error could print document numbers.
def test_cleaning():
    assert clean("evil\x1b[31mname\n") == "evil?[31mname?"
    assert safe_error("bad value 078-05-1120 at 1234567") == "bad value [number] at [number]"
    assert safe_error("row 12 col 3") == "row 12 col 3"


# Scenario: the CSV report, masked and with formula-like values.
# Protects: CSV holds the same information as the screen, masked, and cells
# can't run as spreadsheet formulas.
# A failure means the saved report leaks numbers or is unsafe to open.
def test_csv_report(tmp_path):
    reports = REPORTS + [FileReport("=HYPERLINK(1).csv", FileResult([
        Replacement("ssn", "123-45-6789", "XXX-XX-XXXX", "-x")]))]
    path = tmp_path / "r.csv"
    write_report_csv(path, reports, [], show_originals=False)
    rows = list(csv.reader(path.open(encoding="utf-8")))
    assert rows[0] == ["file", "location", "type", "original", "replacement", "note"]
    assert rows[1] == ["statements.xlsx", "Sheet1!B4", "account", "******345", "ACCT1", ""]
    assert rows[2][5] == "new ID"
    assert ["notes.pdf", "", "", "", "", "SKIPPED: image-only PDF (needs OCR)"] in rows
    assert ["bad.docx", "", "", "", "", "FAILED: BadZipFile: File is not a zip file"] in rows
    assert ["statements.xlsx", "", "", "", "", "warning: Sheet1!A2: formula changed; check that it still works"] in rows
    assert rows[-1][:2] == ["'=HYPERLINK(1).csv", "'-x"]
    assert "000012345" not in path.read_text()


# Scenario: CSV report with originals shown.
# Protects: --show-originals applies to the CSV too.
# A failure means the file and screen disagree.
def test_csv_report_show_originals(tmp_path):
    path = tmp_path / "r.csv"
    write_report_csv(path, REPORTS, [], show_originals=True)
    assert "000012345" in path.read_text()


# Scenario: singular wording.
# Protects: "1 account number", "2 SSNs" read naturally.
# A failure means every report reads awkwardly (cosmetic only).
def test_summary_plurals():
    one = [FileReport("a.csv", FileResult([Replacement("account", "1234567", "ACC9", "x")]))]
    text = format_report(one, header="h", output_folder="o", show_originals=False)
    assert "Summary: 1 scrubbed, 0 skipped | 0 SSNs, 1 account number" in text


# Scenario: names and places holding two suspected numbers, 87654321 and
# AB1234567, in every way they can be written there.
# Protects: each is masked whatever its leading zeros, dashes, spaces and
# capitals, and whatever "_", "/" or "-" stands beside it; the text around it
# stays as it is, dates included.
# A failure means a file name or column header shows a full account number.
@pytest.mark.parametrize("text, expected", [
    ("Acct_87654321.csv", "Acct_*****321.csv"),
    ("Sheet 0087654321!B2", "Sheet *******321!B2"),
    ("(Account 8765-4321)", "(Account ****-*321)"),
    ("sub/87654321/f.csv", "sub/*****321/f.csv"),
    ("x-87654321-ab1234567 2026-01-15.pdf", "x-*****321-******567 2026-01-15.pdf"),
    ("sub\\87654321\\f.csv", "sub\\*****321\\f.csv"),
    ("(Account ab-1234567)", "(Account **-****567)"),
    ("x-AB-1234567.pdf", "x-**-****567.pdf"),
    ("AB 1234567 and 8765\u20114321", "** ****567 and ****\u2011*321"),
    ("87654321_87654321", "*****321_*****321"),
])
def test_hide_numbers(text, expected):
    assert hide_numbers(text, {account_key("87654321"), account_key("AB1234567")}) == expected


# Scenario: listed numbers 1234567 and 0000012 beside longer numbers, codes,
# row numbers and masks; and no listed number at all.
# Protects: a listed number is never masked inside a longer one, a short one
# doesn't blank out row numbers, and masked text is not masked again.
# A failure means the report damages places the user needs to find a cell.
def test_hide_numbers_leaves_the_rest():
    keys = {account_key("1234567"), account_key("0000012")}
    for text in ("ref 12345678.csv", "X1234567Y", "91234567", "row 12, column A (Ref)", "page 12",
                 "****567", ""):
        assert hide_numbers(text, keys) == text
    assert hide_numbers("ref 0000012", keys) == "ref ****012"
    assert hide_numbers("ref 1234567", set()) == "ref 1234567"


# Scenario: suspected numbers of every group, each also in the name of a file,
# a place, a warning or an error; two of those files failed or were skipped.
# Protects: none is readable in the printed report or the CSV, however it is
# written there; showing originals leaves the names as they are.
# A failure means the report, which people share, gives away account numbers.
def test_names_and_places_are_masked(tmp_path):
    reports = [
        FileReport("Acct_87654321.xlsx",
                   FileResult([Replacement("ssn", "123-45-6789", "XXX-XX-XXXX", "Acct 8765-4321!B2")],
                              ["sheet renamed to 'Acct 0087654321'"]),
                   suspects=[Sighting("87654321", "file name", "label"),
                             Sighting("234567890", "row 2, column A (Ref 234-567890)", "nine_digits"),
                             Sighting("99887766", "row 3, column A (Ref 99887766)", "unlabelled")]),
        FileReport("ab-1234567.docx", error="KeyError: part A1B2C3D4",
                   suspects=[Sighting("AB1234567", "file name", "label"),
                             Sighting("A1B2C3D4", "file name", "list")]),
        FileReport("55443322.txt", FileResult(skipped="unsupported: 55443322"),
                   suspects=[Sighting("55443322", "file name", "unlabelled")]),
    ]
    suspects = collect_suspects((r.name, r.suspects) for r in reports if r.copied)

    def both(show):
        """The printed report and the CSV, as one text."""
        path = tmp_path / "r.csv"
        write_report_csv(path, reports, suspects, show)
        return path.read_text(encoding="utf-8") + format_report(
            reports, header="h", output_folder="out", show_originals=show, suspects=suspects)

    text = both(False)
    # Without separators, so no way of writing a number slips through.
    bare = text.replace("-", "").replace(" ", "").replace("_", "").upper()
    for number in ("87654321", "234567890", "99887766", "AB1234567", "1234567", "A1B2C3D4", "55443322"):
        assert number not in bare, number
    assert "Acct_*****321.xlsx: file name" in text and "**-****567.docx   FAILED" in text
    assert "row 3, column A (Ref *****766)" in text
    assert "Acct_87654321.xlsx" in both(True) and "Acct 8765-4321!B2" in both(True)
