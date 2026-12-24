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
      -> ColumnCell records (number + heading) and the places where a list
         of numbers ends because a new column starts

KEY RULES
    * A PDF has no tables, only text at positions, and lines can't be relied
      on: many statements draw none. So only positions are used.
    * When unsure, no heading is given: the number is then treated as it
      always was (listed as unsure if long). A wrong heading would list an
      order number as a likely account, and an owner who approved it would
      have it replaced in every later file.
    * The first words straight above a number decide. The search stops at a
      title, at another heading and at a wide blank band, so a table never
      borrows the heading of the table above it.
    * A heading counts only in a row of headings: a lone line above a number
      is a title or a sentence.
    * A number needs another cell in its row, and none that labels it
      ("Order number  99887701").
    * Time grows with the page, not with its square: SpanIndex finds what is
      near a position, so nothing is compared with everything else on the
      page. It only narrows the search; every rule is still checked exactly.
    * Reading on into the next column ends a list of numbers; reading on
      straight down doesn't, also when names stand to the left of the list
      ("Main  66001133" under "Accounts:  66001122").
    * Distances are measured in heights of the number itself, so the rules
      fit any print size.
"""

from __future__ import annotations

import bisect
import re
from dataclasses import dataclass
from typing import Dict, Iterator, List, Optional, Sequence, Tuple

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


class SpanIndex:
    """Finds the numbered things near a position along one direction.

    The stretch from low to high is cut into equal parts, and each thing is
    noted in every part it reaches into. Two things that touch always share
    a part, so looking there misses none; it can give things that don't
    touch, which the caller must check.
    """

    def __init__(self, low: float, high: float, parts: int):
        self._low = low
        self._parts = parts
        self._width = max((high - low) / parts, 1.0)
        self._numbers: Dict[int, List[int]] = {}

    def _reach(self, low: float, high: float) -> range:
        """The parts between two positions, both included."""
        first, last = (min(max(int((at - self._low) / self._width), 0), self._parts)
                       for at in (low, high))
        return range(first, last + 1)

    def add(self, low: float, high: float, number: int) -> None:
        """Note thing `number`, which reaches from low to high."""
        for part in self._reach(low, high):
            self._numbers.setdefault(part, []).append(number)

    def near(self, low: float, high: float) -> List[List[int]]:
        """The numbers noted near low..high: a list per part, as added."""
        return [self._numbers[part] for part in self._reach(low, high) if part in self._numbers]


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
    words  the cells with a real word, by sideways position
    possible_headings  the same, without the words that are a value in a row
           of values ("Closed" beside an amount)

    For its own use:
    _titles   the lines standing alone, in page order (is_title)
    _bands    above, but only the bands that can end a table
    _wider    per cell, the nearest earlier cell with a wider band (gap_before)
    _huge     the few cells far taller than the rest
    _tallest  the height of the tallest cell that isn't huge
    _mates    the answers mates() gave so far
    """

    # How many parts the block's width is cut into for finding words above.
    _PARTS = 100

    def __init__(self, cells: List[_Cell], own: str):
        self.cells = cells
        self.own = own
        self._mates: Dict[int, List[_Cell]] = {}  # answers of mates()
        # A few huge letters (a watermark) would make every row search run
        # over the whole page, so they are kept apart and always looked at.
        # Measured against the height 9 in 10 cells don't exceed, so at most
        # a tenth is kept apart, also on a page full of text squashed flat.
        heights = sorted(cell.height for cell in cells)
        usual = 4 * heights[(len(heights) - 1) * 9 // 10]
        self._huge = [cell for cell in cells if cell.height > usual]
        self._tallest = max((h for h in heights if h <= usual), default=0.0)

        self.above: List[float] = []
        lowest = float("-inf")
        for cell in cells:
            self.above.append(cell.top - lowest)
            lowest = max(lowest, cell.bottom)
        # The bands that can end a table: above words, or as tall as the cell
        # below them. A smaller one above a big number is just line spacing.
        self._bands = [blank if blank > cell.height or _is_words(cell.text, own)
                       else float("-inf") for blank, cell in zip(self.above, cells)]
        # Per cell, the nearest earlier cell with a wider band above it (-1 if
        # none), so gap_before() can jump instead of walking.
        self._wider: List[int] = []
        for index, blank in enumerate(self._bands):
            earlier = index - 1
            while earlier >= 0 and self._bands[earlier] <= blank:
                earlier = self._wider[earlier]
            self._wider.append(earlier)

        # Words by their sideways position: all of them, and only those that
        # are not a value in a row of values. Titles in page order.
        left, right = min(c.left for c in cells), max(c.right for c in cells)
        self.words = SpanIndex(left, right, self._PARTS)
        self.possible_headings = SpanIndex(left, right, self._PARTS)
        self._titles: List[int] = []
        for index, cell in enumerate(cells):
            if not _is_words(cell.text, own):
                continue
            self.words.add(cell.left, cell.right, index)
            if not self.is_data(index):
                self.possible_headings.add(cell.left, cell.right, index)
            if self.is_title(index):
                self._titles.append(index)

    def gap_before(self, index: int, blank: float) -> int:
        """The nearest cell before this one with a band wider than blank above.

        The first cell has an endless band above it, so there is always one,
        except before the first cell itself (-1).
        """
        at = index - 1
        while at >= 0 and self._bands[at] <= blank:
            at = self._wider[at]
        return at

    def title_before(self, index: int) -> int:
        """The nearest title before this cell, or -1."""
        at = bisect.bisect_left(self._titles, index)
        return self._titles[at - 1] if at else -1

    def over(self, value: _Cell, before: int, words: SpanIndex) -> Iterator[int]:
        """Words straight above a number, nearest first, from an index of them.

        before  only cells before this index are given
        """
        lists = [(numbers, bisect.bisect_left(numbers, before))
                 for numbers in words.near(value.left, value.right)]
        while True:
            # The last one left in any of the lists comes next.
            at = max((numbers[end - 1] for numbers, end in lists if end), default=-1)
            if at < 0:
                return
            lists = [(numbers, end - 1 if end and numbers[end - 1] == at else end)
                     for numbers, end in lists]
            cell = self.cells[at]
            if _shared(cell, value) > MIN_TOUCH * value.height and not _same_row(cell, value):
                yield at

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
        # Huge cells from further up; those met above are not taken twice.
        found.extend(cell for cell in self._huge if cell not in found)
        return [cell for cell in found if cell not in skip and _same_row(cell, box)]

    def below(self, index: int) -> float:
        """The blank band under this cell, or infinity if nothing follows."""
        cell = self.cells[index]
        middle = (cell.top + cell.bottom) / 2
        for at in range(index + 1, len(self.cells)):
            if self.cells[at].top >= middle:
                return self.cells[at].top - cell.bottom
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
    # Nothing above a wide blank band belongs to this table: the cell just
    # under the band is the last one that can.
    last = block.gap_before(index, MAX_BLANK * value.height)
    # The first words over the number, passing over values in earlier rows
    # ("N/A", "Closed").
    lowest = next(block.over(value, index, block.possible_headings), -1)
    # A title that comes first belongs to another table: this one has no
    # heading. (A title right over the number is itself the first words.)
    if lowest < max(last, block.title_before(index), 0):
        return [], index
    lines = [block.cells[lowest]]
    # Further lines of the same heading must be tight above it, so this can't
    # cross a wide blank band either.
    for at in block.over(value, lowest, block.words):
        cell = block.cells[at]
        if any(_same_row(cell, line) for line in lines):
            continue
        if (lines[0].top - cell.bottom > TIGHT * value.height
                or len(lines) == MAX_HEADING_LINES):
            break
        lines.insert(0, cell)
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


def _directly_above(upper: Optional[_Cell], cell: _Cell) -> bool:
    """True if upper stands higher in the same column than cell."""
    return (upper is not None and upper.top < cell.top
            and not _same_row(upper, cell) and _shared(upper, cell) > 0)


def page_layout(chars: Sequence[_Char], directions: Dict[int, Tuple[float, float]],
                settings: Settings) -> Tuple[List[ColumnCell], List[int]]:
    """Read one page's layout for TextScrubber.plan().

    chars, directions  what pdf_handler._page_chars returned
    Returns (numbers that have a heading, positions where a cell with a digit
    ends a list), both in page-text order. A cell ends a list when it has
    another cell to its left, unless the text read just before it is directly
    above it: then the list goes on down the column.
    """
    groups = split_cells(chars, directions)
    # With no such word on the page nothing can be labelled: skip the work.
    keywords = (*settings.account_keywords, *settings.ssn_keywords)
    if not any(contains_keyword(cell.text, keywords) for cells in groups for cell in cells):
        return [], []
    # The cell read just before each one, in the order of the page text.
    in_order = sorted((cell for cells in groups for cell in cells), key=lambda c: c.start)
    before = {id(cell): earlier for earlier, cell in zip([None, *in_order], in_order)}
    columns: List[ColumnCell] = []
    cell_starts: List[int] = []
    for cells in groups:
        block = _Block(cells, settings.ssn_replacement)
        # Positions only compare within one writing direction, so a cell read
        # just before in another one is never "directly above".
        same_direction = {id(cell) for cell in cells}
        for index, cell in enumerate(cells):
            if not _has_digit(cell.text):
                continue
            earlier = before[id(cell)] if id(before[id(cell)]) in same_direction else None
            if (any(mate.left < cell.left for mate in block.mates(index))
                    and not _directly_above(earlier, cell)):
                cell_starts.append(cell.start)
            heading = _heading_for(block, index, settings) if _is_number(cell.text) else ""
            if heading:
                columns.append(ColumnCell(cell.start, cell.end, heading))
    return sorted(columns, key=lambda column: column.start), sorted(cell_starts)
