"""
WHAT IS UNDER TEST
    scrubber/report.py: the printed report, the --report CSV and the Excel
    list of suspected accounts.

HOW IT WORKS
    Builds FileReport objects by hand (no documents) and checks the text; the
    Excel list is written to tmp_path and opened again.
"""

from __future__ import annotations

import csv
import os

import openpyxl
import pytest

from scrubber import report as report_module
from scrubber.detectors import account_key
from scrubber.handlers import FileResult
from scrubber.report import (
    MAX_UNSURE_ROWS,
    FileReport,
    clean,
    format_report,
    hide_numbers,
    safe_error,
    save_suspects_list,
    write_report_csv,
)
from scrubber.scrub import Replacement
from scrubber.suspects import Sighting, Suspect, collect_suspects
from tests.conftest import zip_text

RECORDS = [
    Replacement("account", "000012345", "ACCT1", "Sheet1!B4"),
    Replacement("account", "87654321", "ACCT4", "Sheet2!C9"),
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
    text = report()
    assert "Sheet1!B4  account  ******345   -> ACCT1" in text
    assert "Sheet2!C9  account  *****321    -> ACCT4" in text
    assert "Sheet1!E4  SSN      ***-**-1120 -> XXX-XX-XXXX" in text
    assert "  warning: Sheet1!A2: formula changed" in text
    assert "clean.csv\n  (nothing replaced)" in text
    assert "notes.pdf   SKIPPED: image-only PDF (needs OCR)" in text
    assert "bad.docx   FAILED: BadZipFile: File is not a zip file" in text
    assert "Summary: 2 scrubbed, 1 skipped, 1 failed | 1 SSN, 2 account numbers\n" in text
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
    assert rows[2][5] == ""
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
    # One listed number, read across "." and "," only between digits.
    ("Statement 87654321.2026.csv", "Statement ********.*026.csv"),
    ("(87654321,2026)", "(********,*026)"),
    ("87654321, 87654321.", "*****321, *****321."),
    # Listed with a sign between its groups.
    ("Ref 8765) 4321", "Ref ****) *321"),
    ("8765 / 4321 x 8765\u200b4321", "**** / *321 x ****\u200b*321"),
])
def test_hide_numbers(text, expected):
    assert hide_numbers(text, {
        account_key("87654321"), account_key("AB1234567"), "876543212026"}) == expected


# Scenario: listed numbers 1234567 and 0000012 beside longer numbers, codes,
# row numbers and masks; and no listed number at all.
# Protects: a listed number is never masked inside more digits, a short one
# doesn't blank out row numbers, and masked text is not masked again. Glued to
# letters it is masked: a file name like "Stmt1234567.csv" shows it in full.
# A failure means the report damages places the user needs to find a cell.
def test_hide_numbers_leaves_the_rest():
    keys = {account_key("1234567"), account_key("0000012")}
    for text in ("ref 12345678.csv", "Stmt12345678.csv", "91234567", "X91234567Y", "row 12, column A (Ref)", "page 12",
                 "****567", ""):
        assert hide_numbers(text, keys) == text
    assert hide_numbers("Stmt1234567.csv", keys) == "Stmt****567.csv"
    assert hide_numbers("X1234567Y 01234567Z", keys) == "X****567Y *****567Z"
    assert hide_numbers("AB1234567", {account_key("AB1234567")}) == "******567"
    assert hide_numbers("XAB1234567", {account_key("AB1234567")}) == "XAB1234567"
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


# ------------------------------------------------------ the Excel list
def saved_list(path, sightings, file_name="a.csv"):
    """Write the list for these sightings; return the sheet Suspected's rows."""
    suspects = collect_suspects([(file_name, sightings)])
    for number, suspect in enumerate(suspects, 4):
        suspect.suggested_id = "" if suspect.group == "possible_ssn" else f"ACCT{number}"
    assert save_suspects_list(path, suspects) is True
    workbook = openpyxl.load_workbook(path)
    assert workbook.sheetnames == ["Suspected", "How to use"]
    assert workbook["Suspected"].freeze_panes == "A3"
    return [list(row) for row in workbook["Suspected"].iter_rows(values_only=True)]


# Scenario: a list with a likely account, one with letters, a possible SSN and
# an unsure number in 25 places.
# Protects: full numbers as text with their leading zeros, a suggested ID for
# all but the possible SSN, the reason, group, places and their real count;
# only the owner can read the file, and no temporary file stays behind.
# A failure means copied rows make a wrong dictionary entry, an SSN is offered
# as an account, or others on the computer can read the numbers.
def test_suspects_list_contents(tmp_path):
    path = tmp_path / "accounts.suspected.xlsx"
    rows = saved_list(path, [
        Sighting("0087654321", "row 2", "column"), Sighting("AB-7654321", "row 3", "label"),
        Sighting("212345678", "row 4", "nine_digits"),
        *[Sighting("99887766", f"row {n}", "unlabelled") for n in range(25)]])
    assert rows[0][0].startswith("FULL numbers") and "private" in rows[0][0]
    assert rows[1] == ["Account Number", "Account ID", "Why", "Group", "Files", "Where", "Places"]
    assert rows[2] == ["0087654321", "ACCT4", "under an account heading", "suspected account",
                       "a.csv", "a.csv: row 2", 1]
    assert rows[3][:4] == ["AB7654321", "ACCT5", "after an account word", "suspected account"]
    assert rows[4][:4] == ["212345678", None, "9 digits with no label", "possible SSN"]
    assert rows[5][0] == "99887766" and rows[5][3:5] == ["long number", "a.csv"] and rows[5][6] == 25
    assert rows[5][5].count("row ") == 20 and rows[5][5].endswith(" (+5 more places)")
    cells = openpyxl.load_workbook(path)["Suspected"]["A"][2:]
    assert all(cell.number_format == "@" and cell.data_type == "s" for cell in cells)
    if os.name == "posix":
        assert path.stat().st_mode & 0o077 == 0
    assert [p.name for p in tmp_path.iterdir()] == [path.name]


# Scenario: a suspected number in a file and a place named like formulas, with
# a control character.
# Protects: every cell is stored as text; no part of the workbook holds a formula.
# A failure means a file name can run something when the owner opens the list,
# or an odd name stops the list from being written.
def test_suspects_list_no_formulas(tmp_path):
    path = tmp_path / "list.xlsx"
    rows = saved_list(path, [Sighting("87654321", "=2+2\x1b", "column")], "=1+1.csv")
    assert rows[2][4:6] == ["=1+1.csv", "=1+1.csv: =2+2?"]
    assert "<f>" not in zip_text(path) and "<f " not in zip_text(path)


# Scenario: a run that finds nothing, after one that did; then once more.
# Protects: the earlier list is deleted, and having none is fine.
# A failure means the owner approves numbers from an old list.
def test_old_list_removed_when_nothing_found(tmp_path):
    path = tmp_path / "list.xlsx"
    saved_list(path, [Sighting("87654321", "x", "column")])
    assert save_suspects_list(path, []) is False and not path.exists()
    assert save_suspects_list(path, []) is False


# Scenario: more unsure numbers than the list holds, and as many likely ones;
# then a sheet that is full.
# Protects: likely ones are all there; a last row says how many are left out,
# in neither of the columns people copy.
# A failure means numbers are left out in silence, or the note ends up in the
# dictionary.
def test_unsure_rows_capped_with_count(tmp_path, monkeypatch):
    count = MAX_UNSURE_ROWS + 3
    many = [Sighting(str(first + n), "x", reason) for n in range(count)
            for first, reason in ((10000000, "column"), (20000000, "unlabelled"))]
    rows = saved_list(tmp_path / "list.xlsx", many)[2:]
    assert sum(row[3] == "suspected account" for row in rows) == count
    assert sum(row[3] == "long number" for row in rows) == MAX_UNSURE_ROWS
    assert rows[-1][:3] == [None, None, "...and 3 more, also still readable"]
    monkeypatch.setattr(report_module, "MAX_LIST_ROWS", 5)
    rows = saved_list(tmp_path / "list.xlsx", many)[2:]
    assert len(rows) == 6 and rows[-1][2] == f"...and {2 * count - 5} more, also still readable"


# Scenario: the list can't be put in place.
# Protects: the error is passed on, the earlier list stays, and the temporary
# file with full numbers is gone.
# A failure means full numbers stay behind in a hidden file.
def test_suspects_list_failure_leaves_nothing(tmp_path, monkeypatch):
    path = tmp_path / "list.xlsx"
    saved_list(path, [Sighting("87654321", "x", "column")])
    before = path.read_bytes()

    def fail(*args):
        raise PermissionError("in use")

    monkeypatch.setattr(report_module.os, "replace", fail)
    with pytest.raises(PermissionError):
        save_suspects_list(path, collect_suspects([("a", [Sighting("99887766", "x", "column")])]))
    assert [p.name for p in tmp_path.iterdir()] == ["list.xlsx"] and path.read_bytes() == before


# Scenario: half-written lists beside the dictionary: an old one and a young
# one of this dictionary, an old one of another, and files named much alike.
# Protects: only the old one of this dictionary goes, also when the run has
# nothing to list.
# A failure means full numbers stay behind after a crash, or a file is deleted
# that is in use or not ours.
def test_old_half_written_lists_are_removed(tmp_path):
    old = tmp_path / ".accounts.suspected-ab12_xyz.xlsx"
    kept = [tmp_path / name for name in (
        ".accounts.suspected-young123.xlsx", ".other.suspected-ab12_xyz.xlsx",
        ".accounts.suspected-notes.xlsx", "accounts.suspected-ab12_xyz.xlsx")]
    for suspects in ([], [Suspect("87654321", "87654321", "label", [("a.csv", "row 2")], 1)]):
        for path in (old, *kept):
            path.write_bytes(b"x")
            if "young" not in path.name:
                os.utime(path, (0, 0))
        save_suspects_list(tmp_path / "accounts.suspected.xlsx", suspects)
        assert not old.exists() and all(path.exists() for path in kept)
