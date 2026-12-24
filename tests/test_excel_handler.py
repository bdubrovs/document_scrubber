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
from openpyxl.worksheet.formula import ArrayFormula

from scrubber.dictionary import AccountDictionary
from scrubber.handlers.excel_handler import scrub_xlsx
from scrubber.scrub import TextScrubber
from tests.conftest import zip_text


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
    assert [c.value for c in ws[2]][:5] == ["Ann", "ACCT1", "XXX-XX-XXXX", "acct ACCT4", 12345678.5]
    assert ws["F2"].value == datetime(2024, 1, 15)
    assert [c.value for c in ws[3]][:4] == ["Bob", "ACCT2", "XXX-XX-XXXX", "fine"]
    assert ws["B2"].number_format == "@"
    assert {r.location for r in result.replacements} == {
        "Clients!B2", "Clients!C2", "Clients!D2", "Clients!B3", "Clients!C3"}


# Scenario: several sheets, each with its own header row.
# Protects: every sheet is scrubbed using its own headers.
# A failure means second and later sheets keep sensitive data.
def test_all_sheets(tmp_path, scrubber):
    wb = openpyxl.Workbook()
    wb.active.append(["Plain"])
    wb.active.append([76543210])
    other = wb.create_sheet("Second")
    other.append(["Acct"])
    other.append([87654321])
    out, _ = run(tmp_path, scrubber, wb)
    assert out.worksheets[0]["A2"].value == 76543210  # no account header there
    assert out["Second"]["A2"].value == "ACCT4"


# Scenario: an account number unlabelled on sheet 1 and labelled on sheet 2,
# scrubbed by the handler alone (no discovery pass).
# Protects: the post-save check refuses the output instead of leaking the
# sheet-1 copy (the CLI's discovery pass makes this case succeed).
# A failure means an unlabelled copy of a replaced number ships.
def test_unlabelled_copy_fails_safe(tmp_path, scrubber):
    wb = openpyxl.Workbook()
    wb.active.append(["Plain"])
    wb.active.append([87654321])
    other = wb.create_sheet("Second")
    other.append(["Acct"])
    other.append([87654321])
    with pytest.raises(ValueError, match="still readable"):
        run(tmp_path, scrubber, wb)
    assert not (tmp_path / "out.xlsx").exists()


# Scenario: as above, but the unlabelled copy is written without the
# leading zeros the labelled one has (Excel drops them from number cells).
# Protects: the post-save check treats 123456 and 000123456 as one account.
# A failure means the same account ships readable in another format.
def test_unlabelled_copy_without_zeros_fails_safe(tmp_path, scrubber):
    wb = openpyxl.Workbook()
    wb.active.append(["Plain"])
    wb.active.append([123456])
    other = wb.create_sheet("Second")
    other.append(["Acct"])
    other.append(["000123456"])
    with pytest.raises(ValueError, match="still readable"):
        run(tmp_path, scrubber, wb)
    assert not (tmp_path / "out.xlsx").exists()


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
    assert ws["A2"].value == "ACCT1" and ws["A2"].font.bold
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


# Scenario: sensitive values outside cells: sheet name, page header and
# footer, workbook properties, a hyperlink, a data-validation list and a
# defined name.
# Protects: every place a workbook stores text is scrubbed, sheet names stay
# valid Excel names, and report locations use the new sheet name.
# A failure means SSNs hide in parts of the workbook users rarely look at.
def test_parts_outside_cells(tmp_path, scrubber):
    from openpyxl.workbook.defined_name import DefinedName
    from openpyxl.worksheet.datavalidation import DataValidation

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Acct 98765432"
    ws["A1"] = "go"
    ws["A1"].hyperlink = "https://x/?ssn=123-45-6789"
    ws.oddHeader.center.text = "SSN 234-56-7890"
    ws.oddFooter.left.text = "acct 000012345"
    wb.properties.title = "SSN 345-67-8901"
    rule = DataValidation(type="list", formula1='"456-78-9012,other"')
    rule.add("B2")
    ws.add_data_validation(rule)
    wb.defined_names["secret"] = DefinedName("secret", attr_text='"567-89-0123"')
    out, result = run(tmp_path, scrubber, wb)
    raw = zip_text(tmp_path / "out.xlsx")
    for original in ("98765432", "123-45-6789", "234-56-7890", "000012345",
                     "345-67-8901", "456-78-9012", "567-89-0123"):
        assert original not in raw, original
    assert out.worksheets[0].title == "Acct ACCT4"
    assert "Acct ACCT4!A1 (link)" in {r.location for r in result.replacements}
    assert "sheet renamed to 'Acct ACCT4'; check formulas that refer to it" in result.warnings


# Scenario: last3 mode masks a sheet name with "*", which Excel forbids, and
# two sheets end up with the same name.
# Protects: renamed sheets are always valid and unique.
# A failure means the scrubbed workbook can't be saved or opened.
def test_sheet_names_stay_valid(tmp_path, make_settings, dictionary_path):
    s = TextScrubber(make_settings(mode="last3"), None)
    wb = openpyxl.Workbook()
    wb.active.title = "Acct 87654321"
    wb.create_sheet("Acct 99654321")
    out, _ = run(tmp_path, s, wb)
    assert [w.title for w in out.worksheets] == ["Acct _____321", "Acct _____321 (2)"]


# Scenario: a sheet holding a picture and a pivot table.
# Protects: users are told what was not checked.
# A failure means unread content goes unmentioned.
def test_unreadable_content_warnings():
    from types import SimpleNamespace

    from scrubber.handlers.excel_handler import _warn_unreadable
    from scrubber.handlers import FileResult

    result = FileResult()
    _warn_unreadable(SimpleNamespace(title="S", _images=[1], _pivots=[1]), result)
    assert result.warnings[0] == "S: 1 picture(s) were not checked"
    assert result.warnings[1].startswith("S: pivot tables are kept")


# Scenario: a sheet with a title, a date and an empty row above its header,
# accounts and SSNs stored as text and numbers, and a second sheet with its
# header in row 1 and a TRUE cell in it.
# Protects: the header is found on each sheet by itself; new accounts, with
# letters too, are replaced and a dropped SSN zero is restored below it.
# A failure means new account numbers in bank exports are missed.
def test_header_below_titles(tmp_path, scrubber):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Export"
    ws["A1"], ws["A2"] = "First Example Bank", "Export of 2026-01-15"
    for column, label in enumerate(["Client", "Account Number", "SSN", "Order"], 1):
        ws.cell(4, column, label)
    ws.append(["T0", "000012345", 78051120, 33000001])
    ws.append(["T1", 9988001122, "219099999", 33000002])
    ws.append(["T2", "CD1122334", None, 33000003])
    other = wb.create_sheet("Other")
    other.append(["Active", "Account Number", "Order"])
    other.append([True, 9988001123, 33000004])
    out, result = run(tmp_path, scrubber, wb)
    rows = list(out["Export"].iter_rows(values_only=True))
    assert rows[0][0] == "First Example Bank" and rows[1][0] == "Export of 2026-01-15"
    assert rows[3:] == [("Client", "Account Number", "SSN", "Order"),
                        ("T0", "ACCT1", "XXX-XX-XXXX", 33000001),
                        ("T1", "ACCT4", "XXX-XX-XXXX", 33000002),
                        ("T2", "ACCT5", None, 33000003)]
    assert list(out["Other"].iter_rows(values_only=True))[1] == (True, "ACCT6", 33000004)
    assert result.replacements[0].location == "Export!B5"


# Scenario: a title above the header, and a first data row holding only a
# name and TRUE, with its account number missing.
# Protects: a TRUE cell is read as data, not as a column label.
# A failure means the row under the header looks like more labels, so the
# header is not recognised and the accounts are missed.
def test_true_is_not_a_label(tmp_path, scrubber):
    wb = openpyxl.Workbook()
    for row in (["First Example Bank"], ["Client", "Active", "Account Number"],
                ["Ann", True, None], ["Bob", False, 9988001122]):
        wb.active.append(row)
    out, _ = run(tmp_path, scrubber, wb)
    assert out.active["C4"].value == "ACCT4"


# Scenario: a titled sheet with an empty row and an array formula's total
# inside it, then one more account with letters.
# Protects: such a formula is not a column label, so the header stays.
# A failure means accounts below a total are missed.
def test_array_formula_is_not_a_label(tmp_path, scrubber):
    wb = openpyxl.Workbook()
    for row in (["First Example Bank"], ["Client", "Total", "Account Number"],
                ["Ann", 10, 9988001122], [], ["All", ArrayFormula("B5", "=SUM(B3:B3)"), "closed"],
                ["Bob", 11, "CD1122334"]):
        wb.active.append(row)
    out, _ = run(tmp_path, scrubber, wb)
    assert [out.active[c].value for c in ("C3", "C5", "C6")] == ["ACCT4", "closed", "ACCT5"]
