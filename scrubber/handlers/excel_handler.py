"""
Scrubs Excel workbooks (.xlsx), including Google Sheets downloaded as .xlsx.

WHERE IT SITS
    Called by cli.py through handlers.handler_for() for .xlsx files.

DATA FLOW
    workbook (openpyxl, formatting kept)
      -> every sheet; tables.py finds the header row that applies to each row
         (usually row 1, or a lower one when title rows come first)
      -> every cell value:
           text      -> scrubbed with its column header as a hint
           numbers   -> turned into digits text and scrubbed the same way
                        (Excel often stores account numbers and SSNs as numbers)
           formulas  -> the formula text is scrubbed too; a changed formula
                        gets a warning so the user can check it still works
           dates/booleans -> left alone
      -> cell comments and hyperlinks, sheet names, page headers/footers,
         data-validation lists and messages, defined names and workbook
         properties are scrubbed too
      -> saved to target, then every part of the saved file is re-checked
         (office_zip.verify_output); if anything sensitive is left, the
         output is deleted

KEY RULES
    * A replaced number becomes text ("ACCT1"), since an ID isn't a number.
    * Under an SSN header, a number with fewer than 9 digits gets its leading
      zeros back first (Excel turns 012345678 into 12345678).
    * A renamed sheet keeps a valid Excel name (31 characters, no * ? / \\ [ ] :).
    * openpyxl does not keep charts and some drawings; the README lists this.
    * Pictures and links to other workbooks can't be checked: warnings say so.
    * openpyxl writes a fresh package, so a page-1 thumbnail picture is never
      carried into the output.
"""

from __future__ import annotations

import re
from pathlib import Path

import openpyxl
from openpyxl.comments import Comment
from openpyxl.compat import safe_string
from openpyxl.worksheet.formula import ArrayFormula, DataTableFormula

from scrubber.detectors import contains_keyword
from scrubber.handlers import FileResult
from scrubber.handlers.office_zip import check_zip_limits, verify_output
from scrubber.scrub import TextScrubber
from scrubber.tables import header_rows


def _number_text(value) -> str:
    """12345 -> "12345"; 12345.0 -> "12345"; other floats -> "" (not ID-like).

    openpyxl saves 16 digits, so a very long decimal can turn into a whole
    number in the copy; it is read as that number.
    """
    if isinstance(value, bool):
        return ""
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, float) and re.fullmatch(r"-?\d+", safe_string(value)):
        return safe_string(value)
    return ""


def _grid_text(value) -> str:
    """A cell's value as text for finding header rows; "" for an empty cell."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return str(int(value))  # "TRUE" would read as a column label
    if isinstance(value, (ArrayFormula, DataTableFormula)):
        return "="  # openpyxl gives these as objects; any formula reads the same
    return str(value)


def scrub_xlsx(source: Path, target: Path, scrubber: TextScrubber) -> FileResult:
    """Scrub one .xlsx workbook from source into target."""
    check_zip_limits(source)
    result = FileResult()
    workbook = openpyxl.load_workbook(source)  # formulas kept as formulas

    _scrub_properties(workbook, scrubber, result)
    # Sheet names first, so every location in the report uses the new name.
    _scrub_sheet_titles(workbook, scrubber, result)
    _scrub_defined_names(workbook.defined_names, "defined names", scrubber, result)

    for sheet in workbook.worksheets:
        # The sheet as text, to find the headers used as column hints. It is
        # taken before any cell changes; no header text goes into the report.
        rows = list(sheet.iter_rows())  # always from row 1, column A
        grid = [[_grid_text(cell.value) for cell in row] for row in rows]
        header_of = header_rows(grid, scrubber)

        for row, header_index in zip(rows, header_of):
            # Cells with no header (titles, the header row itself) get no hint.
            headers = grid[header_index] if header_index is not None else [""] * len(row)
            for cell, header in zip(row, headers):
                location = f"{sheet.title}!{cell.coordinate}"
                _scrub_cell(cell, header, location, scrubber, result)
                _scrub_comment(cell, location, scrubber, result)
                _scrub_hyperlink(cell, location, scrubber, result)

        _scrub_headers_footers(sheet, scrubber, result)
        _scrub_data_validation(sheet, scrubber, result)
        _scrub_defined_names(sheet.defined_names, f"{sheet.title} defined names", scrubber, result)
        _warn_unreadable(sheet, result)

    if getattr(workbook, "_external_links", None):
        result.warnings.append("links to other workbooks keep cached values that were NOT scrubbed")

    workbook.save(target)
    workbook.close()
    # Re-read every part of the saved file; delete it if anything is left
    # (for example in a pivot-table cache openpyxl carries over unread).
    verify_output(target, result.replacements, scrubber)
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
        if isinstance(value, float):
            # A decimal is never replaced, but 44332211.5 is listed when
            # 44332211 is in the dictionary. Read as openpyxl will save it, so
            # the check of the saved file finds the same text.
            scrubber.plan(safe_string(value), location)
        return  # dates, booleans, decimals: nothing to scrub
    if header and contains_keyword(header, scrubber.settings.ssn_keywords) and len(digits) in (7, 8):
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


def _scrub_text(value, location: str, scrubber: TextScrubber, result: FileResult):
    """Scrub a text value that isn't a cell; return the (maybe new) value."""
    if not isinstance(value, str) or not value:
        return value
    new_value, records = scrubber.scrub(value, location)
    result.replacements.extend(records)
    return new_value


def _scrub_properties(workbook, scrubber: TextScrubber, result: FileResult) -> None:
    """Scrub workbook properties (File > Properties: title, author, ...)."""
    props = workbook.properties
    for name in ("title", "subject", "creator", "keywords", "description",
                 "lastModifiedBy", "category", "identifier", "contentStatus"):
        setattr(props, name, _scrub_text(getattr(props, name, None),
                                         f"workbook properties ({name})", scrubber, result))


# Characters Excel forbids in sheet names (the last3 mask uses "*").
_BAD_SHEET_CHARS = re.compile(r"[\[\]:*?/\\]")


def _scrub_sheet_titles(workbook, scrubber: TextScrubber, result: FileResult) -> None:
    """Scrub sheet names, keeping them valid (31 chars max, unique, legal characters)."""
    used = {sheet.title for sheet in workbook.worksheets}
    for sheet in workbook.worksheets:
        new_title, records = scrubber.scrub(sheet.title, "sheet name")
        if not records:
            continue
        new_title = _BAD_SHEET_CHARS.sub("_", new_title)[:31]
        base, counter = new_title, 1
        used.discard(sheet.title)
        while new_title in used:
            counter += 1
            suffix = f" ({counter})"
            new_title = base[:31 - len(suffix)] + suffix
        used.add(new_title)
        sheet.title = new_title
        result.replacements.extend(records)
        result.warnings.append(f"sheet renamed to '{new_title}'; check formulas that refer to it")


def _scrub_headers_footers(sheet, scrubber: TextScrubber, result: FileResult) -> None:
    """Scrub the page header and footer text (left, centre and right parts)."""
    for which in ("oddHeader", "oddFooter", "evenHeader", "evenFooter", "firstHeader", "firstFooter"):
        header_footer = getattr(sheet, which, None)
        if header_footer is None:
            continue
        for part_name in ("left", "center", "right"):
            part = getattr(header_footer, part_name, None)
            if part is not None and part.text:
                part.text = _scrub_text(part.text, f"{sheet.title} page {which[-6:].lower()}",
                                        scrubber, result)


def _scrub_hyperlink(cell, location: str, scrubber: TextScrubber, result: FileResult) -> None:
    """Scrub a cell hyperlink's address, display text and tooltip."""
    link = cell.hyperlink
    if link is None:
        return
    for name in ("target", "display", "tooltip", "location"):
        setattr(link, name, _scrub_text(getattr(link, name, None), f"{location} (link)", scrubber, result))


def _scrub_data_validation(sheet, scrubber: TextScrubber, result: FileResult) -> None:
    """Scrub drop-down lists and input/error messages of data validation rules."""
    for rule in sheet.data_validations.dataValidation:
        for name in ("formula1", "formula2", "prompt", "promptTitle", "error", "errorTitle"):
            setattr(rule, name, _scrub_text(getattr(rule, name, None),
                                            f"{sheet.title} data validation", scrubber, result))


def _scrub_defined_names(names, label: str, scrubber: TextScrubber, result: FileResult) -> None:
    """Scrub the formulas/values of defined names (Formulas > Name Manager)."""
    for defined in names.values():
        defined.attr_text = _scrub_text(defined.attr_text, label, scrubber, result)


def _warn_unreadable(sheet, result: FileResult) -> None:
    """Warn about sheet content that can't be checked or isn't kept."""
    if getattr(sheet, "_images", None):
        result.warnings.append(f"{sheet.title}: {len(sheet._images)} picture(s) were not checked")
    if getattr(sheet, "_pivots", None):
        result.warnings.append(f"{sheet.title}: pivot tables are kept; their cache is checked "
                               f"after saving and the file fails if anything is left")
