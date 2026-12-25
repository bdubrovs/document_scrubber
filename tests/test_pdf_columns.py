"""
WHAT IS UNDER TEST
    scrubber/handlers/pdf_columns.py: finding table cells on a PDF page and
    the heading printed above each number.

HOW IT WORKS
    Each test draws a small table with PyMuPDF at given positions, reads the
    page back exactly as pdf_handler.py does, and asks page_layout() which
    numbers have a heading. Nothing is scrubbed here (test_pdf_handler.py
    does that). Every number is made up: 66... stands for an account and
    77... for something else (an order, a check, a reference).
"""

from __future__ import annotations

import time

import pymupdf
import pytest

from scrubber.dictionary import AccountDictionary
from scrubber.handlers import pdf_columns, pdf_handler
from scrubber.handlers.pdf_columns import SpanIndex, page_layout, split_cells
from scrubber.handlers.pdf_handler import _page_chars
from scrubber.scrub import TextScrubber
from tests.conftest import draw_table

X = (60, 210, 360)  # left edges of three columns
HEADINGS = ("Date", "Account Number", "Order No")
ROW = ("01/02/2026", "66001122", "77001122")


def new_page():
    """An empty page in a new document (which the page keeps alive)."""
    return pymupdf.open().new_page()


def layout(page, settings):
    """Return ({number: its heading}, [cells that start right of another])."""
    chars, directions = _page_chars(page, lambda text: False)
    text = "".join(char for char, *_ in chars)
    columns, cell_starts = page_layout(chars, directions, settings)
    starts = [text[at:].split()[0] for at in cell_starts]
    return {text[c.start:c.end]: c.header for c in columns}, starts


# --------------------------------------------------- pages for test_matched
def plain(page, align="lll"):
    """Three columns with two rows; the columns aligned as given."""
    middle = {"l": 0, "r": 80, "c": 40}
    columns = [x + middle[side] for x, side in zip(X, align)]
    draw_table(page, [HEADINGS, ROW, ("01/03/2026", "66001133", "77001133")], columns, align=align)


def right_aligned(page):
    """Every column lined up on the right."""
    plain(page, "rrr")


def centred(page):
    """Every column centred."""
    plain(page, "ccc")


def centred_heading(page):
    """Centred headings over values lined up on the left."""
    draw_table(page, [HEADINGS], (100, 250, 400), align="ccc")
    draw_table(page, [ROW, ("01/03/2026", "66001133", "77001133")], (75, 215, 375), top=98)


def wrapped(page):
    """Every heading printed over two lines."""
    draw_table(page, [("Posting", "Account", "Order"), ("Date", "Number", "Ref")], X, pitch=12)
    draw_table(page, [ROW, ("01/03/2026", "66001133", "77001133")], X, top=110)


def wrapped_beside_one_line(page):
    """"Account" over "Number", beside headings of one line."""
    draw_table(page, [("", "Account", ""), ("Date", "Number", "Order Ref")], X, pitch=12)
    draw_table(page, [ROW, ("01/03/2026", "66001133", "77001133")], X, top=110)


def not_available_between(page):
    """A row without an account: "N/A" stands in the column."""
    draw_table(page, [HEADINGS, ROW, ("01/03/2026", "N/A", "77001144"),
                      ("01/04/2026", "66001133", "77001133")], X)


def two_line_description(page):
    """A description of two lines, with the numbers centred beside it."""
    draw_table(page, [("Description", "Account Number", "Order No")], X)
    for top, account, order in ((100, "66001122", "77001122"), (140, "66001133", "77001133")):
        draw_table(page, [("Transfer to",), ("savings",)], (60,), top=top, pitch=12)
        draw_table(page, [("", account, order)], X, top=top + 6)


def dated_headings(page):
    """Headings holding a date and a year."""
    draw_table(page, [("2026", "Account Number", "Value on 12/31/2025"), ROW,
                      ("01/03/2026", "66001133", "77001133")], X)


def fixed_width(page):
    """A printout: every row is one string, lined up with spaces."""
    rows = [HEADINGS, ROW, ("01/03/2026", "66001133", "77001133")]
    for number, row in enumerate(rows):
        page.insert_text((60, 80 + 18 * number), "".join(cell.ljust(18) for cell in row),
                         fontsize=9, fontname="cour")


def number_in_two_fonts(page):
    """The last digits of each account in bold."""
    draw_table(page, [HEADINGS, (ROW[0], "", ROW[2]), ("01/03/2026", "", "77001133")], X)
    for top, account in ((98, "66001122"), (116, "66001133")):
        page.insert_text((210, top), account[:5], fontsize=10)
        page.insert_text((210 + pymupdf.get_text_length(account[:5], fontsize=10), top),
                         account[5:], fontsize=10, fontname="hebo")


# Scenario: the same small table in the layouts statements use.
# Protects: both accounts get the heading of their column, whichever row
# they are in, and no order number does.
# A failure means accounts in that kind of table are missed, or an order
# number is listed as a likely account.
@pytest.mark.parametrize("draw", [
    plain, right_aligned, centred, centred_heading, wrapped, wrapped_beside_one_line,
    not_available_between, two_line_description, dated_headings, fixed_width,
    number_in_two_fonts,
], ids=lambda draw: draw.__name__)
def test_matched(make_settings, draw):
    page = new_page()
    draw(page)
    assert layout(page, make_settings())[0] == {
        "66001122": "Account Number", "66001133": "Account Number"}


# Scenario: a table with a column headed "SSN" and one headed "Order No".
# Protects: SSN headings are found like account headings.
# A failure means plain 9-digit SSNs in PDF tables are missed.
def test_ssn_heading(make_settings):
    page = new_page()
    draw_table(page, [("Name", "SSN", "Order No"), ("Pat", "212345678", "77001122"),
                      ("Sam", "212345679", "77001133")], X)
    assert layout(page, make_settings())[0] == {"212345678": "SSN", "212345679": "SSN"}


# Scenario: a table that goes on over two pages, with and without its
# headings printed again.
# Protects: repeated headings work on every page; without them nothing is
# guessed, so the numbers are listed for review.
# A failure means later pages are missed, or matched to the wrong table.
def test_second_page(make_settings):
    page = new_page()
    draw_table(page, [HEADINGS, ("01/05/2026", "66001155", "77001155")], X)
    assert layout(page, make_settings())[0] == {"66001155": "Account Number"}
    page = new_page()
    draw_table(page, [("01/05/2026", "66001155", "77001155"),
                      ("01/06/2026", "66001166", "77001166")], X)
    assert layout(page, make_settings()) == ({}, [])


# ----------------------------------------------- pages for test_not_matched
def account_summary_title(page):
    """A title over the first column, close above the headings."""
    draw_table(page, [("Account Summary",), ("Reference", "Date", "Amount"),
                      ("77001122", "01/02/2026", "$5.00"), ("77001133", "01/03/2026", "$6.00")], X)


def account_summary_title_over_values(page):
    """A title straight over numbers that have no headings."""
    draw_table(page, [("Account Summary",), ("77001122", "01/02/2026", "$5.00")], X)


def account_type(page):
    """"Account" over "Type": a heading for something else."""
    draw_table(page, [("Posting", "Account", "Order"), ("Date", "Type", "Ref")], X, pitch=12)
    draw_table(page, [("01/02/2026", "77001122", "77001133")], X, top=110)


def lone_number_below(page):
    """A number with nothing beside it, lined up with the column."""
    plain_first_row(page)
    draw_table(page, [("", "77001122", "")], X, top=116)


def plain_first_row(page):
    """The headings and one row whose account is not a number."""
    draw_table(page, [HEADINGS, ("01/02/2026", "Closed", "None")], X)


def section_after_title(page):
    """A new section under the table: a title, then a row of its own."""
    plain_first_row(page)
    draw_table(page, [("Shipping",)], (60,), top=128)
    draw_table(page, [("Parcel", "77001122", "Sent")], X, top=152)


def label_tight_below(page):
    """A label and its value straight under the table's last row."""
    plain_first_row(page)
    draw_table(page, [("Order number", "77001122")], X, top=116)


def after_a_wide_blank(page):
    """Lined-up text a long way below the table."""
    plain_first_row(page)
    draw_table(page, [("Total", "77001122", "None")], X, top=160)


def far_right_values(page):
    """Values pushed far to the right of a heading lined up on the left."""
    draw_table(page, [("Date", "Account Number", "Notes")], (60, 160, 420))
    draw_table(page, [("01/02/2026", "77001122", "None")], (60, 380, 420), top=98, align="lrl")


def stands_in_text(page):
    """The number is part of a sentence, with double spaces around it."""
    draw_table(page, [HEADINGS, ("", "Paid  77001122  today", "None")], X)


def title_spaced_above(page):
    """"Account" is a title over the table, not the start of "Number"."""
    draw_table(page, [("", "Account", ""), ("Date", "Number", "Order No")], X, pitch=24)
    draw_table(page, [("01/02/2026", "77001122", "77001133")], X, top=122)


def under_two_headings(page):
    """The number sits under the ends of two headings."""
    draw_table(page, [("Date", "Order No", "Account Number")], (60, 210, 266))
    draw_table(page, [("01/02/2026", "77001122")], (60, 236), top=98)


def heading_not_in_a_row(page):
    """"Account Number" stands alone above a row: a title or a sentence."""
    draw_table(page, [("", "Account Number", ""), ("Paid", "77001122", "None")], X)


def upper_line_is_a_value(page):
    """The line over "Number" is part of a row of values."""
    draw_table(page, [("$5.00", "Account", ""), ("Date", "Number", "Order No")], X, pitch=12)
    draw_table(page, [("01/02/2026", "77001122", "77001133")], X, top=110)


def four_lines(page):
    """More lines than a heading has: this is a paragraph."""
    draw_table(page, [("", "Account", ""), ("", "number", ""), ("", "for the", ""),
                      ("Date", "sender", "Order No")], X, pitch=12)
    draw_table(page, [("01/02/2026", "77001122", "77001133")], X, top=134)


def scrubbed_heading(page):
    """An SSN replacement stands where the heading should be."""
    draw_table(page, [("Date", "XXX-XX-XXXX Account Number", "Notes"),
                      ("01/02/2026", "77001122", "None")], (60, 210, 400))


def heading_barely_touches(page):
    """The end of the heading is only a hair over the number."""
    draw_table(page, [("Date", "Account Number", "Notes")], (60, 160, 420))
    end = 160 + pymupdf.get_text_length("Account Number", fontsize=10)
    draw_table(page, [("01/02/2026", "77001122", "None")], (60, end - 1.5, 420), top=98)


def neighbour_is_a_replacement(page):
    """An SSN replacement stands in the row of headings."""
    draw_table(page, [("", "Account", ""), ("XXX-XX-XXXX", "Number", "Order No")], X, pitch=12)
    draw_table(page, [("01/02/2026", "77001122", "None")], X, top=110)


# Scenario: numbers that line up with "Account Number" or "Account ..." but
# belong to something else, or can't be judged safely.
# Protects: unsure means no heading, so the number is only listed.
# A failure means order numbers and references are listed as likely accounts,
# and if approved, replaced in every later file.
@pytest.mark.parametrize("draw", [
    account_summary_title, account_summary_title_over_values, account_type,
    lone_number_below, section_after_title, label_tight_below, after_a_wide_blank,
    far_right_values, stands_in_text, scrubbed_heading, title_spaced_above,
    under_two_headings, heading_not_in_a_row, upper_line_is_a_value, four_lines,
    neighbour_is_a_replacement, heading_barely_touches,
], ids=lambda draw: draw.__name__)
def test_not_matched(make_settings, draw):
    page = new_page()
    draw(page)
    assert layout(page, make_settings())[0] == {}


# Scenario: two tables on one page; "Account Number" and "Order No" swap
# places in the second.
# Protects: the nearest headings win.
# A failure means the second table is read with the first one's headings.
def test_stacked_tables(make_settings):
    page = new_page()
    draw_table(page, [HEADINGS, ROW], X)
    draw_table(page, [("Date", "Order No", "Account Number"),
                      ("01/03/2026", "77001133", "66001133")], X, top=122)
    assert layout(page, make_settings())[0] == {
        "66001122": "Account Number", "66001133": "Account Number"}


# Scenario: a table on pages turned by 90, 180 and 270 degrees, and a table
# drawn sideways or upside down on an upright page.
# Protects: rows and columns are found whichever way the text runs.
# A failure means accounts on landscape pages are missed.
@pytest.mark.parametrize("turn", [90, 180, 270])
def test_rotated(make_settings, turn):
    expected = {"66001122": "Account Number", "66001133": "Account Number"}
    page = new_page()
    plain(page)
    page.set_rotation(turn)
    assert layout(page, make_settings())[0] == expected

    source = pymupdf.open()
    plain(source.new_page())
    page = new_page()
    page.show_pdf_page(page.rect, source, 0, rotate=turn)
    assert layout(page, make_settings())[0] == expected


# Scenario: a row that also holds a number in big print, whose top is well
# below the headings.
# Protects: the space above big print is not taken for the end of the table.
# A failure means accounts beside a large total or balance are missed.
def test_big_number_in_the_row(make_settings):
    page = new_page()
    draw_table(page, [("Date", "Account Number", "Total")], X, size=6)
    page.insert_text((360, 128), "88", fontsize=24)
    draw_table(page, [("01/02/2026", "66001122")], X, top=120, size=6)
    assert layout(page, make_settings())[0] == {"66001122": "Account Number"}


# Scenario: a number far down the page, beside one huge letter that starts at
# the top, with ordinary lines (in another column) in between.
# Protects: a cell much taller than the rest still counts as part of a row.
# A failure means a number beside a large logo is taken to start its row.
def test_huge_letter(make_settings):
    page = new_page()
    draw_table(page, [("Account notes",)] * 20, (400,), top=80)
    page.insert_text((20, 700), "I", fontsize=700)
    page.insert_text((300, 600), "66001122", fontsize=10)
    assert layout(page, make_settings())[1] == ["66001122"]


# Scenario: text drawn at a slant, such as a "PAID" stamp with a number.
# Protects: it is left out instead of being given a row or a column.
# A failure means a stamp over a table changes what is found, or crashes.
def test_slanted_text_ignored(make_settings):
    page = new_page()
    plain(page)
    page.insert_text((215, 160), "77009999", fontsize=10,
                     morph=(pymupdf.Point(215, 160), pymupdf.Matrix(30)))
    chars, directions = _page_chars(page, lambda text: False)
    cells = [cell.text for group in split_cells(chars, directions) for cell in group]
    assert "66001122" in cells and "77009999" not in cells
    assert "77009999" not in layout(page, make_settings())[0]


# Scenario: a sideways note that ends above a row, so it is read just before the
# number in that row; its turned position seems to be above the number.
# Protects: only text in the same writing direction counts as directly above.
# A failure means an account list can run across the cells of one row.
def test_sideways_text_is_not_above(make_settings):
    page = new_page()
    page.insert_text((400, 60), "Sideways note in the margin of this statement",
                     fontsize=10, rotate=270)
    page.insert_text((210, 300), "66001122", fontsize=10)
    page.insert_text((60, 300), "Account", fontsize=10)
    assert layout(page, make_settings())[1] == ["66001122"]


# Scenario: one line of text whose pieces are one blank, two blanks, or a
# gap wider than a letter apart (with no blank in between).
# Protects: what counts as one cell, whatever way a PDF stores the gap.
# A failure means two columns are read as one value, or a value is cut up.
def test_split_cells():
    chars, left = [], 0.0
    for piece, gap in (("Account No", 0), ("  ", 0), ("66001122", 0), ("77001122", 11), ("end", 9)):
        left += gap
        for char in piece:
            chars.append((char, pymupdf.Rect(left, 0, left + 3, 12), 10.0, 1))
            left += 3
    (cells,) = split_cells(chars, {1: (1.0, 0.0)})
    assert [cell.text for cell in cells] == ["Account No", "66001122", "77001122end"]


# Scenario: the cells of one row, and a sentence.
# Protects: a number cell read after something to its left in its row is
# reported; the first of a row and numbers inside a sentence are not.
# A failure means a list runs from one column into the next, or a list in a
# sentence is cut.
def test_cell_starts(make_settings):
    page = new_page()
    draw_table(page, [("Accounts:",), ("66001122", "66001133", "77001122"),
                      ("Accounts: 66001144 66001155",)], X)
    assert layout(page, make_settings())[1] == ["66001133", "77001122"]


# Scenario: a page without any account or SSN word, and one with no text.
# Protects: such pages give nothing (and cost nothing).
# A failure means an error on blank pages, or guesses without a heading.
def test_nothing_to_find(make_settings):
    page = new_page()
    assert layout(page, make_settings()) == ({}, [])
    draw_table(page, [("Date", "Order No"), ("01/02/2026", "77001122")], X)
    assert layout(page, make_settings()) == ({}, [])


# Scenario: 20 dense pages, each 58 rows of 6 columns.
# Protects: looking for headings stays fast on long statements.
# A failure means a long statement takes minutes.
def test_dense_pages_are_fast(make_settings):
    headings = ("Date", "Account Number", "Order No", "Check No", "Amount", "Notes")
    rows = [headings] + [("01/02/2026", str(66000000 + n), str(77000000 + n), str(770000 + n),
                          "$5.00", "Transfer") for n in range(57)]
    page = new_page()
    draw_table(page, rows, [30 + 90 * n for n in range(6)], top=40, size=8, pitch=13)
    chars, directions = _page_chars(page, lambda text: False)
    settings = make_settings()
    started = time.perf_counter()
    for _ in range(20):
        columns, _ = page_layout(chars, directions, settings)
    assert time.perf_counter() - started < 5
    assert len(columns) == 57


def comparisons_on_crowded_page(monkeypatch, scrubber, cells, text_of):
    """How many pairs of positions are compared to read one crowded page.

    cells    how many cells the page holds, 20 in a row
    text_of  text_of(n) -> the text of cell n
    Counting is the same on every computer, which timing is not.
    """
    page = pymupdf.open().new_page(width=2000, height=60 + 7 * cells / 20)
    page.insert_text((20, 20), "Account Number", fontsize=6)
    for n in range(cells):
        page.insert_text((20 + 95 * (n % 20), 40 + 7 * (n // 20)), text_of(n), fontsize=5)
    count = [0]

    def counted(real):
        """The same function, counting its calls."""
        def wrapper(*args):
            count[0] += 1
            return real(*args)
        return wrapper

    with monkeypatch.context() as patch:
        for module, name in ((pdf_columns, "_same_row"), (pdf_columns, "_shared"),
                             (pdf_handler, "_same_row")):
            patch.setattr(module, name, counted(getattr(module, name)))
        chars, directions = _page_chars(page, scrubber.is_own_replacement)
        page_layout(chars, directions, scrubber.settings)
    return count[0]


# Scenario: a page crowded with numbers and words, and one where every other
# cell is a replacement, as in a heavily scrubbed page; each at two sizes.
# Protects: four times the cells take about four times the work, not sixteen.
# A failure means a crowded page, or scrubbing a scrubbed file again, takes
# many times longer than it should.
@pytest.mark.parametrize("text_of", [
    lambda n: str(60000000 + n) if n % 3 == 0 else "word",
    lambda n: "XXX-XX-XXXX" if n % 2 else str(60000000 + n),
], ids=["numbers", "replacements"])
def test_work_grows_with_the_page(monkeypatch, make_settings, dictionary_path, text_of):
    scrubber = TextScrubber(make_settings(mode="last3"), AccountDictionary.load(dictionary_path))
    small, large = (comparisons_on_crowded_page(monkeypatch, scrubber, cells, text_of)
                    for cells in (500, 2000))
    assert 0 < large < 6 * small


# Scenario: things of different lengths along a line, some past its ends.
# Protects: everything that touches a stretch is among what SpanIndex gives.
# A failure means a heading or a row is overlooked.
def test_span_index_misses_nothing():
    spans = [(0, 4), (3, 60), (60, 61), (-50, -40), (99, 500), (20, 20)]
    index = SpanIndex(0, 100, 10)
    for number, (low, high) in enumerate(spans):
        index.add(low, high, number)
    for low, high in [(0, 0), (4, 20), (60, 60), (-45, -41), (450, 460), (61, 98)]:
        touching = {n for n, (a, b) in enumerate(spans) if a <= high and low <= b}
        assert touching <= {n for part in index.near(low, high) for n in part}


# Scenario: most of the text on a page is squashed almost flat, as some
# programs draw hidden text; made-up character boxes at two sizes.
# Protects: the ordinary cells don't all count as huge beside the flat ones,
# so four times the cells still take about four times the work.
# A failure means one odd page can keep the scrubber busy for minutes.
@pytest.mark.parametrize("flat", [0, 0.01])
def test_flat_text_is_fast(monkeypatch, make_settings, flat):
    def comparisons(cells):
        """How many pairs of cells are compared for a page of this size."""
        chars, line = [], 0
        for n in range(cells):
            line += 1
            left, top = 20 + 95 * (n % 20), 40 + 9 * (n // 20)
            height = flat if n % 5 < 3 else 7  # three in five are flat
            for at, char in enumerate("Account" if n % 2 else "66001122"):
                box = pymupdf.Rect(left + 3 * at, top, left + 3 * at + 3, top + height)
                chars.append((char, box, 6.0, line))
        count = [0]
        real = pdf_columns._same_row

        def counted(a, b):
            """_same_row, counting its calls."""
            count[0] += 1
            return real(a, b)

        with monkeypatch.context() as patch:
            patch.setattr(pdf_columns, "_same_row", counted)
            page_layout(chars, {n: (1.0, 0.0) for n in range(1, line + 1)}, make_settings())
        return count[0]

    small, large = comparisons(300), comparisons(1200)
    assert 0 < large < 6 * small
