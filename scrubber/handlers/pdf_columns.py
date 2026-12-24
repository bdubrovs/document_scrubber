"""
Finds table cells on a PDF page, and the heading printed above each number.

WHERE IT SITS
    pdf_handler.py calls page_layout() once per page and hands the result to
    TextScrubber.plan(). This module only looks at positions and words: it
    never changes a page and never decides a replacement.

DATA FLOW
    the page's characters with their positions (pdf_handler._page_chars)
      -> split_cells(): runs of text with a clear gap around them (cells),
         grouped by which way the text runs
      -> for each cell holding one number: look straight up for the heading
         of its column (_heading_for)
      -> ColumnCell records (number + heading) and the places where a cell
         starts that has another cell to its left

KEY RULES
    * A PDF has no tables, only text at positions, and lines can't be relied
      on: many statements draw none. So only positions are used.
    * When unsure, no heading is given: the number is then treated as it
      always was (listed for review if long). A wrong heading would put an
      order number into the dictionary, and from there into every later file.
    * The first words straight above a number decide. The search stops at a
      title, at another heading and at a wide blank band, so a table never
      borrows the heading of the table above it.
    * A heading counts only in a row of headings: a lone line above a number
      is a title or a sentence.
    * A number needs another cell in its row, and none that labels it
      ("Order number  99887701").
    * Distances are measured in heights of the number itself, so the rules
      fit any print size.
"""

from __future__ import annotations

import bisect
import re
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

import pymupdf

from scrubber.detectors import (
    ACCOUNT_CANDIDATE,
    LETTERED_CANDIDATE,
    contains_keyword,
    names_number_column,
    normalize_separators,
)
from scrubber.scrub import ColumnCell
from scrubber.settings import Settings

# All in heights of the number whose heading is looked for.
MAX_BLANK = 2.0   # a taller blank band ends the table
TIGHT = 0.5       # lines closer than this belong to one heading
MIN_TOUCH = 0.25  # a heading must be over the number by at least this much

# "Primary / Account / Number" is the longest heading read.
MAX_HEADING_LINES = 3

# A date or year inside a heading: "Value on 12/31/2025", "(2026)".
_HEADING_DATE = re.compile(r"\(?(?:\d{1,2}/\d{1,2}(?:/\d{2,4})?|(?:19|20)\d{2})[),.:]?")
_YEAR = re.compile(r"(?:19|20)\d{2}")

# How a label for the value to its right ends: "Order No.", "Reference:".
_LABEL_END = re.compile(
    r"(?:(?<![a-z0-9])(?:numbers?|nos?|num|nbr|id)\W*|[:#]\s*)$", re.IGNORECASE)

# A character of page text, exactly as pdf_handler.py makes them: (char, box
# or None, font size, line id).
_Char = Tuple[str, Optional[pymupdf.Rect], float, int]


@dataclass(eq=False)  # two cells are the same only if they are the same object
class _Cell:
    """A run of text with a clear gap around it.

    start, end                where it is in the page text
    left, right, top, bottom  its box, turned so that the text reads left to
                              right and top to bottom
    text                      its text, look-alike dashes and spaces made plain
    """

    start: int
    end: int
    left: float
    right: float
    top: float
    bottom: float
    text: str = ""

    @property
    def height(self) -> float:
        """How tall the cell is, which stands for its print size."""
        return self.bottom - self.top


# ---------------------------------------------------------------------------
# Small questions about text and positions
# ---------------------------------------------------------------------------

def _has_digit(text: str) -> bool:
    """True if any character is a digit."""
    return any(ch.isdigit() for ch in text)


def _is_words(text: str, own: str) -> bool:
    """True if text has a real word: a piece with letters and no digits.

    own is the SSN replacement text. It counts as a value, not as a word.
    """
    return any(any(ch.isalpha() for ch in piece) and not _has_digit(piece)
               for piece in text.replace(own, " ").split())


def _is_heading_text(text: str, own: str) -> bool:
    """True if text could be a column heading: words, dates or a year only."""
    if own in text:
        return False
    if not all(_HEADING_DATE.fullmatch(piece) for piece in text.split() if _has_digit(piece)):
        return False
    return any(ch.isalpha() for ch in text) or _YEAR.fullmatch(text) is not None


def _is_number(text: str) -> bool:
    """True if the whole cell is one account- or SSN-like value."""
    return _has_digit(text) and bool(
        ACCOUNT_CANDIDATE.fullmatch(text) or LETTERED_CANDIDATE.fullmatch(text))


def _same_row(a: _Cell, b: _Cell) -> bool:
    """True if two cells overlap up and down by half the smaller height."""
    return min(a.bottom, b.bottom) - max(a.top, b.top) >= 0.5 * min(a.height, b.height)


def _shared(a: _Cell, b: _Cell) -> float:
    """How far two cells overlap sideways; negative is the gap between them."""
    return min(a.right, b.right) - max(a.left, b.left)


# ---------------------------------------------------------------------------
# Characters to cells
# ---------------------------------------------------------------------------

def _turned(box: pymupdf.Rect, across: int, down: int) -> Tuple[float, float, float, float]:
    """A box as (left, right, top, bottom), turned so its text is upright.

    (across, down) is the way the text runs: (1, 0) is ordinary text, (0, 1)
    runs down the page, (0, -1) up it, and (-1, 0) is upside down.
    """
    if across == 1:
        return box.x0, box.x1, box.y0, box.y1
    if across == -1:
        return -box.x1, -box.x0, -box.y1, -box.y0
    if down == 1:
        return box.y0, box.y1, -box.x1, -box.x0
    return -box.y1, -box.y0, box.x0, box.x1


def split_cells(chars: Sequence[_Char],
                directions: Dict[int, Tuple[float, float]]) -> List[List[_Cell]]:
    """Split a page into cells: one list per way the text runs.

    chars       the page's characters in reading order
    directions  which way each line runs, by line id

    Each list is sorted top to bottom, then left to right. Text drawn at a
    slant is left out: rows and columns mean nothing there.
    """
    text = normalize_separators("".join(char for char, _, _, _ in chars))
    groups: Dict[Tuple[int, int], List[_Cell]] = {}
    cell: Optional[_Cell] = None  # the cell being read
    line, blanks = None, 0        # the line being read; blanks just before here
    for index, (char, box, size, line_id) in enumerate(chars):
        if line_id != line:
            cell, line, blanks = None, line_id, 0
        if box is None or char.isspace():
            # A line break has no box either; the next line id ends the cell.
            blanks += 1
            continue
        x, y = directions[line_id]
        if max(abs(x), abs(y)) < 0.999:
            continue  # slanted
        way = (round(x), round(y))
        left, right, top, bottom = _turned(box, *way)
        # Two blanks in a row, or a gap wider than a letter, end a cell.
        if cell is None or blanks >= 2 or left - cell.right > size:
            cell = _Cell(index, index + 1, left, right, top, bottom)
            groups.setdefault(way, []).append(cell)
        else:
            cell.end = index + 1
            cell.left, cell.right = min(cell.left, left), max(cell.right, right)
            cell.top, cell.bottom = min(cell.top, top), max(cell.bottom, bottom)
        blanks = 0
    for cells in groups.values():
        for found in cells:
            found.text = text[found.start:found.end]
        cells.sort(key=lambda c: (c.top, c.left))
    return list(groups.values())


# ---------------------------------------------------------------------------
# Cells to headings
# ---------------------------------------------------------------------------

class _Block:
    """The cells of one text direction, with the questions asked about them.

    cells  sorted top to bottom; all methods take a cell's index in it
    own    the SSN replacement text
    above  per cell, the blank band above it: its top minus the lowest bottom
           of all earlier cells (negative beside a cell of its own row)
    marks  indexes of the cells that matter when looking upwards: words, and
           cells with a clear blank band above. Skipping the rest (mostly
           numbers) keeps long tables fast.
    """

    def __init__(self, cells: List[_Cell], own: str):
        self.cells = cells
        self.own = own
        self._tallest = max(cell.height for cell in cells)
        self._mates: Dict[int, List[_Cell]] = {}  # answers of mates()
        self.above: List[float] = []
        lowest = float("-inf")
        for cell in cells:
            self.above.append(cell.top - lowest)
            lowest = max(lowest, cell.bottom)
        self.marks = [i for i, cell in enumerate(cells)
                      if _is_words(cell.text, own) or self.above[i] > cell.height]

    def mates(self, index: int) -> List[_Cell]:
        """The other cells in this cell's row."""
        if index not in self._mates:
            cell = self.cells[index]
            self._mates[index] = self.beside(index, cell, [cell])
        return self._mates[index]

    def beside(self, index: int, box: _Cell, skip: Sequence[_Cell]) -> List[_Cell]:
        """The cells in the same row as box, except those in skip.

        index  a cell inside box, from which to search both ways
        """
        found = []
        # Upwards: a cell further up than the tallest one can't reach box.
        for at in range(index, -1, -1):
            if self.cells[at].top < box.top - self._tallest:
                break
            found.append(self.cells[at])
        for at in range(index + 1, len(self.cells)):
            if self.cells[at].top > box.bottom:
                break
            found.append(self.cells[at])
        return [cell for cell in found if cell not in skip and _same_row(cell, box)]

    def below(self, index: int) -> float:
        """The blank band under this cell, or infinity if nothing follows."""
        cell = self.cells[index]
        middle = (cell.top + cell.bottom) / 2
        for later in self.cells[index + 1:]:
            if later.top >= middle:
                return later.top - cell.bottom
        return float("inf")

    def is_data(self, index: int) -> bool:
        """True for a word in a row of values ("Closed" beside an amount)."""
        return any((_has_digit(mate.text) or self.own in mate.text)
                   and not _is_heading_text(mate.text, self.own)
                   for mate in self.mates(index))

    def is_title(self, index: int) -> bool:
        """True for a line of its own, with blank space above and below."""
        room = TIGHT * self.cells[index].height
        return (not self.mates(index) and self.above[index] > room
                and self.below(index) > room)


def _stands_alone(block: _Block, index: int) -> bool:
    """True if a number can't be a table value under a heading.

    That is: nothing else in its row, a wide blank band above, a neighbour so
    close that both are one text, or a label just to its left.
    """
    value, mates = block.cells[index], block.mates(index)
    if not mates or block.above[index] > MAX_BLANK * value.height:
        return True
    if any(-_shared(mate, value) < 0.5 * value.height for mate in mates):
        return True
    left = [mate for mate in mates if mate.right <= value.left + 1]
    return bool(left) and _LABEL_END.search(max(left, key=lambda m: m.right).text) is not None


def _lines_above(block: _Block, index: int) -> Tuple[List[_Cell], int]:
    """The lines of the heading above a number, top to bottom, as printed.

    Returns (lines, index of the lowest one); no lines if there is none.
    """
    value = block.cells[index]
    height = value.height
    lines: List[_Cell] = []
    lowest = index
    # Walk up over the marks, starting with the last one before the number.
    for position in range(bisect.bisect_left(block.marks, index) - 1, -1, -1):
        mark = block.marks[position]
        cell = block.cells[mark]
        if _is_words(cell.text, block.own) and not _same_row(cell, value):
            over = _shared(cell, value) > MIN_TOUCH * height
            if lines:
                # A further line of the same heading must be tight above it.
                if over and not any(_same_row(cell, line) for line in lines):
                    if (lines[0].top - cell.bottom > TIGHT * height
                            or len(lines) == MAX_HEADING_LINES):
                        break
                    lines.insert(0, cell)
            elif over:
                # The first words over the number, unless they are a value in
                # an earlier row ("N/A", "Closed"): then look further up.
                if not block.is_data(mark):
                    lines, lowest = [cell], mark
            elif block.is_title(mark):
                return [], index  # another table's title: this one has no heading
        if block.above[mark] > MAX_BLANK * height:
            break  # nothing above a wide blank band belongs to this table
    return lines, lowest


def _heading_for(block: _Block, index: int, settings: Settings) -> str:
    """The heading that says this number is an account number or SSN, or ""."""
    if _stands_alone(block, index):
        return ""
    lines, lowest = _lines_above(block, index)
    # "Number" alone says nothing, "Account / Number" does; but take no more
    # lines than needed, since the next one up may be a title.
    for count in range(1, len(lines) + 1):
        used = lines[-count:]
        heading = " ".join(line.text for line in used)
        if _has_digit(heading) or block.own in heading:
            return ""
        if not any(names_number_column(heading, keywords, settings.exclude_keywords)
                   for keywords in (settings.account_keywords, settings.ssn_keywords)):
            continue
        # It counts only in a row of headings, none of them over the number too.
        box = _Cell(0, 0, 0, 0, used[0].top, used[-1].bottom)
        mates = block.beside(lowest, box, used)
        is_row = bool(mates) and all(
            _is_heading_text(mate.text, block.own)
            and _shared(mate, block.cells[index]) <= 1 for mate in mates)
        return heading if is_row else ""
    return ""


def page_layout(chars: Sequence[_Char], directions: Dict[int, Tuple[float, float]],
                settings: Settings) -> Tuple[List[ColumnCell], List[int]]:
    """Read one page's layout for TextScrubber.plan().

    chars, directions  what pdf_handler._page_chars returned
    Returns (numbers that have a heading, positions where a cell with a digit
    starts to the right of another cell), both in page-text order.
    """
    groups = split_cells(chars, directions)
    # With no such word on the page nothing can be labelled: skip the work.
    keywords = (*settings.account_keywords, *settings.ssn_keywords)
    if not any(contains_keyword(cell.text, keywords) for cells in groups for cell in cells):
        return [], []
    columns: List[ColumnCell] = []
    cell_starts: List[int] = []
    for cells in groups:
        block = _Block(cells, settings.ssn_replacement)
        for index, cell in enumerate(cells):
            if not _has_digit(cell.text):
                continue
            if any(mate.left < cell.left for mate in block.mates(index)):
                cell_starts.append(cell.start)
            heading = _heading_for(block, index, settings) if _is_number(cell.text) else ""
            if heading:
                columns.append(ColumnCell(cell.start, cell.end, heading))
    return sorted(columns, key=lambda column: column.start), sorted(cell_starts)
