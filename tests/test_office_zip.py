"""
WHAT IS UNDER TEST
    scrubber/handlers/office_zip.py: how the post-save check reads a saved
    Office file (xml_strings, verify_output), above all around longer numbers
    that hold a dictionary account and are left on purpose.

HOW IT WORKS
    Whole small Word and Excel files, made here with the account in different
    layouts, go through run_scrub. A file may only be refused for a real
    leftover, which is made by stopping one replacement from being written.
    Every number is made up.
"""

from __future__ import annotations

import docx
import openpyxl
import pymupdf
import pytest
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from openpyxl.cell.rich_text import CellRichText, TextBlock
from openpyxl.cell.text import InlineFont

from scrubber.handlers import office_zip
from scrubber.run import EXIT_STILL_READABLE, run_scrub
from scrubber.safety import blanker, leftover_reason
from tests.conftest import write_dictionary

KNOWN = "000012345"
LONGER = "000012345-2026"


def run_in(parent, text, tag="w:t"):
    """Add a Word run holding text to parent (a paragraph or a tracked change)."""
    run, node = OxmlElement("w:r"), OxmlElement(tag)
    node.text = text
    node.set(qn("xml:space"), "preserve")
    run.append(node)
    parent.append(run)


def tracked(paragraph, tag, text):
    """Add a tracked change (w:ins or w:del) holding text to a paragraph."""
    change = OxmlElement(tag)
    run_in(change, text, "w:delText" if tag == "w:del" else "w:t")
    paragraph._p.append(change)


def word_layouts():
    """Paragraphs with the longer number in every layout, each as (name, fill it in)."""
    return [
        ("alone", lambda p: p.add_run(LONGER)),
        ("text around", lambda p: p.add_run(f"ref {LONGER}, paid")),
        ("split runs", lambda p: [p.add_run(t) for t in ("ref 0000", "12345", "-20", "26", " paid")]),
        ("account alone in a run", lambda p: [p.add_run(t) for t in (KNOWN, "-2026")]),
        ("tab and line break", lambda p: p.add_run(f"Ref\t{LONGER}\tPaid\n{LONGER}\nend")),
        ("changed text", lambda p: (p.add_run(KNOWN + "-"), tracked(p, "w:del", "2026"),
                                    tracked(p, "w:ins", "2027"))),
        ("amounts and letters", lambda p: p.add_run(f"paid ${KNOWN}, {KNOWN}.50, Stmt{KNOWN}.")),
        ("field code", lambda p: (p.add_run("see"), run_in(p._p, f" REF {KNOWN}", "w:instrText"),
                                  run_in(p._p, "-2026 ", "w:instrText"), p.add_run("page"))),
    ]


# Scenario: Word files with a dictionary account by itself and, in another
# paragraph and in a table cell, inside a longer number: with text before and
# after, split over runs, between tabs, in a tracked change and a field code.
# Protects: the longer number is listed and the file is scrubbed, whatever
# paragraph or cell follows it.
# A failure means a file that can't be scrubbed at all, for no real leftover.
@pytest.mark.parametrize("name, fill", word_layouts(), ids=[n for n, _ in word_layouts()])
def test_word_file_with_a_longer_number(make_settings, tmp_path, name, fill):
    document = docx.Document()
    document.add_paragraph(f"Account {KNOWN}")
    fill(document.add_paragraph())
    document.add_paragraph("Paid")
    cells = document.add_table(rows=1, cols=3).rows[0].cells
    cells[0].text, cells[2].text = "7", "8"
    fill(cells[1].paragraphs[0])
    document.save(str(tmp_path / "a.docx"))
    result = run_scrub([tmp_path / "a.docx"], make_settings())
    assert [r.error for r in result.reports] == [None]
    assert result.exit_code == EXIT_STILL_READABLE
    assert {s.reason for s in result.suspects} == {"contains"}


def excel_file(path, cells):
    """Save a workbook with one row per value, and the longer number in other places."""
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    for value in cells:
        sheet.append([value, 7])
    sheet.oddHeader.left.text = LONGER
    sheet.oddHeader.right.text = "page"
    sheet["C1"].comment = openpyxl.comments.Comment(f"see {LONGER}", "me")
    workbook.save(path)


# Scenario: an Excel file with a dictionary account by itself and inside longer
# numbers in cells with text around them, in a formula, a page header, a comment
# and rich text split over runs, with other cells before and after.
# Protects: as for Word files.
# A failure means a workbook that can't be scrubbed at all.
def test_excel_file_with_a_longer_number(make_settings, tmp_path):
    rich = CellRichText("ref ", TextBlock(InlineFont(b=True), KNOWN), "-2026 paid")
    excel_file(tmp_path / "a.xlsx", [f"Account {KNOWN}", f"ref {LONGER}", "Paid", LONGER, 5,
                                     f'="x {LONGER}"', rich, 12345678.5, f"${KNOWN}", f"Stmt{KNOWN}",
                                     "Account 12345678", "end"])
    dictionary = write_dictionary(tmp_path / "two.xlsx", [(KNOWN, "ACCT1"), ("12345678", "ACCT2")])
    result = run_scrub([tmp_path / "a.xlsx"], make_settings(dictionary=dictionary))
    assert [r.error for r in result.reports] == [None]
    assert "Sheet!A8" in [place for s in result.suspects for _, place in s.places]  # the decimal
    assert {s.reason for s in result.suspects} == {"contains"}


# Scenario: the same layouts, but one replacement isn't written: the account
# also stands by itself, in one run, split over runs or in a cell.
# Protects: a real leftover still stops the file, though a longer number that
# holds the same account is left on purpose.
# A failure means the safety check no longer sees an account left readable.
@pytest.mark.parametrize("pieces", [(f"left {KNOWN} here",), ("left 0000", "12345 here"),
                                    (f"{KNOWN}-20267",), (f"x{LONGER}",),
                                    (f"${KNOWN}",)])
def test_real_leftover_is_still_refused(make_settings, tmp_path, monkeypatch, pieces):
    document = docx.Document()
    for text in (f"Account {KNOWN}", f"ref {LONGER}", "Paid"):
        document.add_paragraph(text)
    document.save(str(tmp_path / "a.docx"))
    excel_file(tmp_path / "a.xlsx", [f"Account {KNOWN}", f"ref {LONGER}", "Paid"])
    real = office_zip.verify_output

    def left_something(target, replacements, scrubber):
        """The saved file, with text a handler failed to scrub added at its end."""
        if target.suffix == ".docx":
            saved = docx.Document(str(target))
            paragraph = saved.add_paragraph()
            for piece in pieces:
                paragraph.add_run(piece)
        else:
            saved = openpyxl.load_workbook(target)
            saved.active.append(["".join(pieces)])
            saved.active.append(["end"])
        saved.save(str(target))
        real(target, replacements, scrubber)

    for handler in ("word_handler", "excel_handler"):
        monkeypatch.setattr(f"scrubber.handlers.{handler}.verify_output", left_something)
    result = run_scrub([tmp_path / "a.docx", tmp_path / "a.xlsx"], make_settings())
    assert ["still readable" in (r.error or "") for r in result.reports] == [True, True]


# Scenario: an SSN by itself, and the same digits inside a longer number, in Word
# with the longer one split at its last dash. Then a real leftover is added.
# Protects: the longer number is listed and gives exit code 3 without stopping
# the file; an SSN left by itself still does.
# A failure means a file that can't be scrubbed, or an SSN let through.
def test_file_with_an_ssn_inside_a_longer_number(make_settings, tmp_path):
    document = docx.Document()
    document.add_paragraph("SSN 123-45-6789")
    paragraph = document.add_paragraph()
    for piece in ("ref 123-45-6789-", "01", " paid"):
        paragraph.add_run(piece)
    document.add_paragraph("end")
    document.save(str(tmp_path / "a.docx"))
    excel_file(tmp_path / "a.xlsx", ["SSN 123-45-6789", "ref 123-45-6789-01", "end"])
    page = pymupdf.open()
    page.new_page().insert_text((50, 60), ["SSN 123-45-6789", "ref 123-45-6789-01", "end"])
    page.save(tmp_path / "a.pdf")
    files = [tmp_path / f"a.{kind}" for kind in ("docx", "xlsx", "pdf")]
    result = run_scrub(files, make_settings())
    assert [r.error for r in result.reports] == [None] * 3
    assert result.exit_code == EXIT_STILL_READABLE
    assert ("12345678901", "ssn_inside", "") in [(s.number, s.reason, s.suggested_id)
                                                      for s in result.suspects]
    strings = ["ref 123-45-6789-01", "left 123-45-6789 here"]
    blank = blanker(["123-45-6789-01"])
    without = [blank(s) for s in strings]
    assert leftover_reason(strings, [], 6, without, without) == "an SSN is still readable"
    assert leftover_reason(strings[:1], [], 6, without[:1], without[:1]) is None


# Scenario: cells and paragraphs that would read as one number if joined, and a
# number split over runs beside a picture's position.
# Protects: neighbours never make a number together, runs still do, and other
# text in a paragraph doesn't hide a number left on purpose.
# A failure means files refused for numbers that aren't there, or a split
# number that the check doesn't see.
def test_what_is_read_together():
    w = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    strings, without = office_zip.xml_strings(
        (f'<x xmlns:w="{w}"><w:p><w:r><w:t>0000</w:t></w:r><w:r><w:t>12345</w:t></w:r></w:p>'
         f"<w:p><w:r><w:t>{LONGER}</w:t></w:r><posOffset>914400</posOffset></w:p></x>").encode(),
        blanker([LONGER]))
    assert KNOWN in strings and strings[0] == f"{KNOWN}\n{LONGER}914400\n"
    assert without[0] == f"{KNOWN}\n{chr(0) * len(LONGER)}914400\n"
    assert not any(LONGER[:9] in text for text in without[1:] if text != KNOWN)


# Scenario: a part without any number left on purpose, and no such numbers at all.
# Protects: such a part isn't copied and searched a second time.
# A failure means big files take longer to check for nothing.
def test_no_second_copy_when_nothing_was_left():
    data = f'<x a="{KNOWN}"><p>paid</p></x>'.encode()
    for blank in (None, blanker([LONGER])):
        strings, without = office_zip.xml_strings(data, blank)
        assert without is None and {KNOWN, "paid"} <= set(strings)
    assert office_zip.xml_strings(f'<x a="{LONGER}"/>'.encode(), blanker([LONGER]))[1] is not None


# Scenario: decimals too long for a workbook, which are saved with 16 digits:
# one that holds a dictionary account, and one that is saved as an account.
# Protects: they are read as they are saved, so the first is listed and the file
# isn't refused, and the second is replaced.
# A failure means a refused workbook, or an account nobody hears about.
def test_decimal_saved_with_fewer_digits(make_settings, tmp_path):
    dictionary = write_dictionary(tmp_path / "long.xlsx", [
        ("44332211", "ACCT1"), ("1234567890123456", "ACCT2")])
    workbook = openpyxl.Workbook()
    for value in ("Account 44332211", 44332211.255069025, 1234567890123455.8, "end"):
        workbook.active.append([value])
    workbook.save(tmp_path / "a.xlsx")
    settings = make_settings(dictionary=dictionary)
    result = run_scrub([tmp_path / "a.xlsx"], settings)
    assert [r.error for r in result.reports] == [None]
    assert [(s.number, s.reason) for s in result.suspects] == [("4433221125506902", "contains")]
    saved = openpyxl.load_workbook(settings.output_folder / "a.xlsx").active
    assert [saved["A1"].value, saved["A3"].value] == ["Account ACCT1", "ACCT2"]
