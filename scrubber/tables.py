"""
Finds the header row of a table, even below title rows.

WHERE IT SITS
    Between the CSV, Excel and Word handlers (handlers/*.py) and scrub.py.
    A handler passes in the text of a whole table; the answer tells it which
    row's text to give TextScrubber.scrub() as each cell's column header.
    Rules about where a table's labels sit belong in this module.

DATA FLOW
    grid of cell texts (rows of columns)
      -> header_rows() reads it from the top down
      -> for every row, the index of the header row that applies to it, or
         None when there is none

    A header row is a row of two or more short labels, at least one naming an
    account or SSN, directly above rows with numbers in that column. Row 1
    also counts, whatever it holds, unless it is just a title: one cell alone
    above a wider table, saying more than "Account Number" or "SSN".

KEY RULES
    * The answer must be the same for a file and its scrubbed copy, or a
      second scrub would change the file again. So a cell holding a
      replacement (ACCT1, ****789) is never a label, and always counts as a
      number below one.
    * The answer is worked out before any cell is changed.
    * Nothing here replaces or lists anything. It does ask the scrubber which
      cells hold numbers, new account numbers included.
    * Once a header is found, it stays in force past empty rows. Only the first
      row of two or more cells after an empty row can end it, and only if all
      its cells are labels. A row of words with "n/a" or "Account closed" in it
      is data: it is passed over, and the row after it is judged instead.
    * A formula ("=SUM(C5:C6)") is never a label.
"""

from __future__ import annotations

from typing import List, Optional, Sequence, Set, Tuple

from scrubber.detectors import has_code, is_empty_value
from scrubber.scrub import TextScrubber

# A label holds no number longer than a year ("Balance 2026").
MAX_LABEL_DIGITS = 4
# Longer text is a sentence, not a column label.
MAX_LABEL_LENGTH = 60
# How many rows below a possible header are searched for a number.
MAX_LOOK_DOWN = 20

# The cells of one row that aren't blank: (column index, text without the
# spaces around it).
Cells = List[Tuple[int, str]]


def header_rows(grid: Sequence[Sequence[str]], scrubber: TextScrubber) -> List[Optional[int]]:
    """Return, for each row of grid, the index of its header row, or None.

    grid      the text of every cell, row by row ("" for an empty cell); rows
              may differ in length
    scrubber  answers what a header's wording means under this run's settings

    A header row has no header itself, so its own entry is None.
    """
    if not grid:
        return []
    filled = [[(column, text.strip()) for column, text in enumerate(row) if text.strip()]
              for row in grid]
    # Row 1 applies until a header is found, unless it is just a title.
    base = None if _is_title(filled, scrubber) else 0
    # A row-1 header naming a number gives way only to another one that does.
    strong_first = base == 0 and _names_number(filled[0], scrubber)

    current = base      # the header row in force
    # Has a header been recognised, so that only an empty row lets another one
    # take over? A first row of labels naming a number needs no further proof,
    # but "Account Number | 87654321" above the header is just a detail line.
    # (Row 1 is never in a column yet, so its numbers are judged without one.)
    settled = strong_first and all(_is_label(text, scrubber) for _, text in filled[0])
    after_gap = False   # was there an empty row since the last wide row?
    answer: List[Optional[int]] = []
    for index, cells in enumerate(filled):
        if not cells:
            after_gap = True
        elif len(cells) > 1:
            is_data = False
            if (after_gap or not settled) and _is_label_row(cells, scrubber):
                may_take_over = (not (current == 0 and strong_first)
                                 or _names_number(cells, scrubber))
                heads = may_take_over and _heads(filled, index, scrubber)
                in_force = filled[current] if current is not None else []
                if _is_data(in_force, cells, scrubber) and not (
                        heads and _names_number(cells, scrubber)):
                    is_data = True
                elif heads:
                    current, settled = index, True
                else:
                    # Labels of some other table: the found header ends here.
                    current = base
            # A row passed over as data leaves the empty row above it counting.
            after_gap = after_gap and is_data
        # A cell alone in its row (a title or note) changes nothing.
        answer.append(None if current == index else current)
    return answer


def _is_title(filled: List[Cells], scrubber: TextScrubber) -> bool:
    """True if row 1 is a title above a wider table, not a header.

    A single cell saying just "Account Number" or "SSN" is still a header,
    unless the first wider row holds labels ("Accounts" above "Order No, Date").
    """
    if len(filled[0]) != 1:
        return False
    first_wide = next((cells for cells in filled if len(cells) > 1), None)
    if first_wide is None:
        return False  # a one-column list: its first cell is the header
    return (not scrubber.is_bare_heading(filled[0][0][1])
            or _is_label_row(first_wide, scrubber))


def _is_label_row(cells: Cells, scrubber: TextScrubber) -> bool:
    """True if every filled cell of the row reads as a column label.

    If the settings or the dictionary allow 4-digit account numbers, "1234" in
    an account column becomes an ID, which is no label. Whether these cells are
    in such a column isn't known yet, so assume they are: then the answer is
    the same before and after a scrub.
    """
    return all(_is_label(text, scrubber, in_column=True) for _, text in cells)


def _is_label(text: str, scrubber: TextScrubber, in_column: bool = False) -> bool:
    """True for short text such as "Client" or "Balance 2026".

    Numbers, codes (AB1234), formulas and anything a scrub replaces or has
    written are never labels. The cheapest checks come first: this runs on many cells.

    in_column  judge the text as if it were in an account column
    """
    if len(text) > MAX_LABEL_LENGTH or text.startswith("=") or not any(ch.isalpha() for ch in text):
        return False
    digits = sum(ch.isdigit() for ch in text)
    if digits > MAX_LABEL_DIGITS or has_code(text) or scrubber.is_replaced(text):
        return False
    if not digits:
        return True
    # Up to 4 digits can still be an account number, if the settings allow it.
    # Judge it under "account number" (or the first keyword in the settings that
    # can mark a column), the header that lets the most values be replaced. The
    # keywords are a tuple in the order written; which one is used here makes
    # no difference to what find() returns.
    column = ""
    if in_column:
        headers = (f"{word} number" for word in scrubber.settings.account_keywords)
        column = next(filter(scrubber.marks_column, headers), "")
    return not scrubber.find(text, column_header=column)


def _names_number(cells: Cells, scrubber: TextScrubber) -> bool:
    """True if a cell names the number itself ("Account Number", "SSN")."""
    return any(scrubber.names_number(text) for _, text in cells)


def _marked_columns(cells: Cells, scrubber: TextScrubber) -> Set[int]:
    """The columns whose label names an account or SSN ("Account closed" is data)."""
    return {column for column, text in cells
            if scrubber.marks_column(text) and not scrubber.is_empty_value(text)}


def _is_data(header: Cells, cells: Cells, scrubber: TextScrubber) -> bool:
    """True if a row of words is data below header, not the labels of a new table.

    It is when any cell holds a word for a missing value ("n/a", "none"), or a
    cell in one of header's marked columns says so about an account ("Account
    closed"). Elsewhere "Account Closed" may well be a label.
    """
    marked = _marked_columns(header, scrubber)
    return any(is_empty_value(text) or (column in marked and scrubber.is_empty_value(text))
               for column, text in cells)


def _heads(filled: List[Cells], row: int, scrubber: TextScrubber) -> bool:
    """True if this row of labels stands above numbers in a marked column.

    Only the next MAX_LOOK_DOWN rows are searched, and only up to another row
    of labels.
    """
    columns = _marked_columns(filled[row], scrubber)
    if not columns:
        return False
    for cells in filled[row + 1:row + 1 + MAX_LOOK_DOWN]:
        if len(cells) > 1 and _is_label_row(cells, scrubber):
            return False
        for column, text in cells:
            if column in columns and (any(ch.isdigit() for ch in text)
                                      or scrubber.is_replaced(text)):
                return True
    return False
