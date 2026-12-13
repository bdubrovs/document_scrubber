"""
WHAT IS UNDER TEST
    scrubber/handlers/excel_handler.py: .xlsx round trips.

HOW IT WORKS
    Each test builds a workbook with openpyxl in tmp_path (text cells,
    numeric cells, formulas, comments, formatting, several sheets), scrubs it
    into another file, and reopens the output to check values and formatting.
    The source file's bytes are compared before and after.
"""

from __future__ import annotations

from datetime import datetime

import openpyxl
import pytest
from openpyxl.comments import Comment
from openpyxl.styles import Font

from scrubber.dictionary import AccountDictionary
from scrubber.handlers.excel_handler import scrub_xlsx
from scrubber.scrub import TextScrubber


@pytest.fixture
def scrubber(make_settings, dictionary_path):
    return TextScrubber(make_settings(), AccountDictionary.load(dictionary_path))


def run(tmp_path, scrubber, workbook):
    """Save workbook as in.xlsx, scrub to out.xlsx; return (output wb, result)."""
    source, target = tmp_path / "in.xlsx", tmp_path / "out.xlsx"
    workbook.save(source)
    before = source.read_bytes()
    result = scrub_xlsx(source, target, scrubber)
    assert source.read_bytes() == before  # original never modified
    return openpyxl.load_workbook(target), result


# Scenario: account and SSN columns stored as numbers, plus free text.
# Protects: numeric cells are scrubbed, SSN zeros restored, other cells kept.
# A failure means account numbers stored as numbers survive in Excel.
def test_numeric_and_text_cells(tmp_path, scrubber):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Clients"
    ws.append(["Name", "Account Number", "SSN", "Notes", "Balance", "Opened"])
    ws.append(["Ann", 12345, 78051120, "acct 87654321", 12345678.5, datetime(2024, 1, 15)])
    ws.append(["Bob", "000023456", "123-45-6789", "fine", 100, datetime(2023, 5, 1)])
    out, result = run(tmp_path, scrubber, wb)
    ws = out["Clients"]
    assert [c.value for c in ws[2]][:5] == ["Ann", "ACC001", "XXX-XX-XXXX", "acct ACC004", 12345678.5]
    assert ws["F2"].value == datetime(2024, 1, 15)
    assert [c.value for c in ws[3]][:4] == ["Bob", "ACC002", "XXX-XX-XXXX", "fine"]
    assert ws["B2"].number_format == "@"
    assert {r.location for r in result.replacements} == {
        "Clients!B2", "Clients!C2", "Clients!D2", "Clients!B3", "Clients!C3"}


# Scenario: several sheets, each with its own header row.
# Protects: every sheet is scrubbed using its own headers.
# A failure means second and later sheets keep sensitive data.
def test_all_sheets(tmp_path, scrubber):
    wb = openpyxl.Workbook()
    wb.active.append(["Plain"])
    wb.active.append([87654321])
    other = wb.create_sheet("Second")
    other.append(["Acct"])
    other.append([87654321])
    out, _ = run(tmp_path, scrubber, wb)
    assert out.worksheets[0]["A2"].value == 87654321  # no account header there
    assert out["Second"]["A2"].value == "ACC004"


# Scenario: bold font, column width and a fill on scrubbed cells.
# Protects: formatting is kept.
# A failure means scrubbed workbooks lose their look.
def test_formatting_kept(tmp_path, scrubber):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Account Number"])
    ws.append(["000012345"])
    ws["A2"].font = Font(bold=True)
    ws.column_dimensions["A"].width = 33
    out, _ = run(tmp_path, scrubber, wb)
    ws = out.active
    assert ws["A2"].value == "ACC001" and ws["A2"].font.bold
    assert ws.column_dimensions["A"].width == 33


# Scenario: formulas holding literal sensitive values, and ordinary ones.
# Protects: literals inside formulas are scrubbed with a warning; normal
# formulas are untouched.
# A failure means sensitive data hides in formulas, or formulas break.
def test_formulas(tmp_path, scrubber):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["X", "Y"])
    ws.append(['="SSN 123-45-6789"', "=SUM(A1:A3)"])
    out, result = run(tmp_path, scrubber, wb)
    assert out.active["A2"].value == '="SSN XXX-XX-XXXX"'
    assert out.active["B2"].value == "=SUM(A1:A3)"
    assert result.warnings == ["Sheet!A2: formula changed; check that it still works"]


# Scenario: a cell comment containing an SSN.
# Protects: comments (notes) are scrubbed and keep their author.
# A failure means SSNs survive in cell notes.
def test_comments(tmp_path, scrubber):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws["A1"] = "x"
    ws["A1"].comment = Comment("SSN 078-05-1120", "Pat")
    ws["B1"] = "y"
    ws["B1"].comment = Comment("nothing here", "Pat")
    out, result = run(tmp_path, scrubber, wb)
    assert out.active["A1"].comment.text == "SSN XXX-XX-XXXX"
    assert out.active["A1"].comment.author == "Pat"
    assert out.active["B1"].comment.text == "nothing here"
    assert result.replacements[0].location == "Sheet!A1 (comment)"


# Scenario: booleans, decimals and an empty sheet.
# Protects: non-text, non-integer values are never touched; empty sheets ok.
# A failure means crashes or changed numbers.
def test_untouched_values(tmp_path, scrubber):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Account Number", "Flag"])
    ws.append([1234567.25, True])
    wb.create_sheet("Empty")
    out, result = run(tmp_path, scrubber, wb)
    assert out.active["A2"].value == 1234567.25 and out.active["B2"].value is True
    assert result.replacements == []
