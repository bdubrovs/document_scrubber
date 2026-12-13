"""
Scrubs Excel workbooks (.xlsx), including Google Sheets downloaded as .xlsx.

WHERE IT SITS
    Called by cli.py through handlers.handler_for() for .xlsx files.

DATA FLOW
    workbook (openpyxl, formatting kept)
      -> every sheet; row 1 of each sheet is its header row
      -> every cell value:
           text      -> scrubbed with its column header as a hint
           numbers   -> turned into digits text and scrubbed the same way
                        (Excel often stores account numbers and SSNs as numbers)
           formulas  -> the formula text is scrubbed too; a changed formula
                        gets a warning so the user can check it still works
           dates/booleans -> left alone
      -> cell comments are scrubbed too
      -> saved to target

KEY RULES
    * A replaced number becomes text ("ACC001"), since an ID isn't a number.
    * Under an SSN header, a number with fewer than 9 digits gets its leading
      zeros back first (Excel turns 012345678 into 12345678).
    * openpyxl does not keep charts and some drawings; the README lists this.
"""

from __future__ import annotations

from pathlib import Path

import openpyxl
from openpyxl.comments import Comment

from scrubber.detectors import contains_keyword
from scrubber.handlers import FileResult
from scrubber.scrub import TextScrubber


def _number_text(value) -> str:
    """12345 -> "12345"; 12345.0 -> "12345"; other floats -> "" (not ID-like)."""
    if isinstance(value, bool):
        return ""
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return ""


def scrub_xlsx(source: Path, target: Path, scrubber: TextScrubber) -> FileResult:
    """Scrub one .xlsx workbook from source into target."""
    result = FileResult()
    workbook = openpyxl.load_workbook(source)  # formulas kept as formulas

    for sheet in workbook.worksheets:
        # Row 1 holds the headers used as column hints.
        headers = {}
        for cell in sheet[1] if sheet.max_row >= 1 else ():
            if cell.value is not None:
                headers[cell.column] = str(cell.value)

        for row in sheet.iter_rows():
            for cell in row:
                header = headers.get(cell.column, "") if cell.row > 1 else ""
                location = f"{sheet.title}!{cell.coordinate}"
                _scrub_cell(cell, header, location, scrubber, result)
                _scrub_comment(cell, location, scrubber, result)

    workbook.save(target)
    workbook.close()
    return result


def _scrub_cell(cell, header: str, location: str, scrubber: TextScrubber, result: FileResult) -> None:
    """Scrub one cell's value in place and record the changes."""
    value = cell.value
    if value is None:
        return

    if isinstance(value, str):
        new_value, records = scrubber.scrub(value, location, column_header=header)
        if records:
            cell.value = new_value
            result.replacements.extend(records)
            if cell.data_type == "f":
                result.warnings.append(f"{location}: formula changed; check that it still works")
        return

    digits = _number_text(value)
    if not digits:
        return  # dates, booleans, decimals: nothing to scrub
    if header and contains_keyword(header, scrubber.settings.ssn_keywords) and len(digits) < 9:
        digits = digits.zfill(9)  # Excel dropped the SSN's leading zeros
    new_value, records = scrubber.scrub(digits, location, column_header=header)
    if records:
        cell.value = new_value
        cell.number_format = "@"  # show the ID as text
        result.replacements.extend(records)


def _scrub_comment(cell, location: str, scrubber: TextScrubber, result: FileResult) -> None:
    """Scrub a cell's comment (note) text, keeping its author."""
    if cell.comment is None or not cell.comment.text:
        return
    new_text, records = scrubber.scrub(cell.comment.text, f"{location} (comment)")
    if records:
        cell.comment = Comment(new_text, cell.comment.author)
        result.replacements.extend(records)
