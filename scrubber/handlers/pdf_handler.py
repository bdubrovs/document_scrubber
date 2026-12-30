"""
Scrubs PDF files with true redaction.

WHERE IT SITS
    Called by cli.py through handlers.handler_for() for .pdf files.

DATA FLOW
    PDF (PyMuPDF)
      -> each page's text, character by character with positions, joined in
         reading order (so a label in one block and its number in the next
         still count as "nearby"); replacement text from an earlier scrub is
         read where it is drawn, next to the text it sits beside
      -> pdf_columns.page_layout() finds the numbers with a heading printed
         above them ("Account Number") and where table cells start
      -> TextScrubber.plan() finds what to replace, from both
      -> a redaction box is placed over each finding (one per text line it
         covers) carrying the replacement text
      -> apply_redactions() REMOVES the original characters from the page,
         then draws the replacement text in their place
      -> form field values, comments (text, author, subject), link
         addresses, bookmarks, document properties and XMP metadata are
         scrubbed as plain text
      -> saved with garbage collection, so no old copy of the text survives
      -> the saved file is re-read; if any replaced value or any SSN-shaped
         number can still be extracted, the output is deleted and an error
         raised

KEY RULES
    * This is real removal, not a black box drawn on top: copy/paste or text
      extraction cannot get the original back.
    * Scrubbing a scrubbed PDF again changes nothing. A redaction's text is
      stored apart from the line it is drawn in, so read as stored, a number
      could seem to follow a label it doesn't belong to. _page_chars moves it
      back to its place first.
    * A file that was never scrubbed can hold a line that looks just like a
      replacement ("ACCT4"), and nothing tells the two apart. So such a line
      is NOT moved if it would come between a label and the number right
      under it in the same block: that number must still be found. What
      remains, only in files holding such a line of their own: elsewhere,
      moving it can change which number comes first after a label; and if it
      stood beside a real account, a second scrub can take the number below.
    * In reading order a table's heading is far from its values: other
      headings and columns come in between. That's why positions are needed
      as well as the page text.
    * Pages with no text layer (scanned images) cannot be read without OCR.
      A PDF with no text at all is skipped and not written; otherwise every
      page holding pictures is named in a warning, and so are attached files
      (which are not scrubbed).
    * Password-protected and damaged PDFs are refused (we can't read them).
      UnreadablePdf says so in plain words, which run.py shows as they are.
    * PyMuPDF opens and repairs a PDF that was cut off early, and often it can
      still be scrubbed. If it can't be saved, _save() checks whether pages
      are gone, and only then calls the file damaged. _scrub_xmp() does the
      same if the XMP metadata is gone. Any other failure keeps its own message.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import AbstractSet, Callable, Dict, Iterable, Iterator, List, Optional, Set, Tuple

import pymupdf

from scrubber.handlers import FileResult
from scrubber.handlers.pdf_columns import SpanIndex, page_layout
from scrubber.safety import blanker, leftover_reason
from scrubber.scrub import Replacement, TextScrubber

# Read all text, including any outside the visible page area (no clipping),
# so nothing hidden is missed.
_TEXT_FLAGS = pymupdf.TEXT_PRESERVE_WHITESPACE | pymupdf.TEXT_PRESERVE_LIGATURES

# One character of page text: (char, bounding box, font size, line id). Line
# breaks, and the spaces put around a replacement that is moved into its line,
# are not on the page, so their box is None.
_Char = Tuple[str, Optional[pymupdf.Rect], float, int]

# The way a line of text runs, as (x, y): (1, 0) is ordinary horizontal text.
_Direction = Tuple[float, float]


@dataclass(eq=False)  # two lines are the same only if they are the same object
class _Line:
    """One line of page text: its id, which way it runs, its characters.

    moved   True once its characters were put into another line
    before  lines to read just before this one, in order
    above, below  the lines before and after it in the same block of text
    """

    line_id: int
    direction: _Direction
    chars: List[_Char]
    moved: bool = False
    before: List["_Line"] = field(default_factory=list)
    above: Optional["_Line"] = None
    below: Optional["_Line"] = None

    @property
    def is_horizontal(self) -> bool:
        """True for ordinary left-to-right text."""
        return self.direction[0] >= 0.999

    def text(self, start: int = 0) -> str:
        """The line's text, from character number start on."""
        return "".join(char for char, _, _, _ in self.chars[start:])

    def first_box(self) -> Optional[pymupdf.Rect]:
        """The box of the first visible character, or None if all blank."""
        return next((box for char, box, _, _ in self.chars
                     if box is not None and not char.isspace()), None)

    def last_box(self) -> Optional[pymupdf.Rect]:
        """The box of the last visible character, or None if all blank."""
        return next((box for char, box, _, _ in reversed(self.chars)
                     if box is not None and not char.isspace()), None)


class UnreadablePdf(ValueError):
    """The PDF can't be read. The message says why and what to do, without a path."""


# What UnreadablePdf says about a file that is empty, damaged, cut off or no PDF.
_NOT_VALID = ("not a valid PDF file. It may be empty or damaged. Download or "
              "export it again, and try again")


def _open_pdf(source: Path) -> pymupdf.Document:
    """Open source, or raise UnreadablePdf if it is locked, empty, damaged or no PDF."""
    try:
        return pymupdf.open(source)
    except pymupdf.FileDataError:  # an empty file's error is a kind of this one
        # PyMuPDF raises the same error when it isn't allowed to read the file,
        # so try reading it to tell the two apart.
        try:
            with open(source, "rb") as handle:
                handle.read(1)
        except OSError as exc:
            raise UnreadablePdf(f"this PDF can't be read ({exc.strerror or 'unknown reason'}). "
                                f"Check that you have permission to open it and that no other "
                                f"program is using it, and try again") from None
        raise UnreadablePdf(_NOT_VALID) from None


def _has_lost_pages(document: pymupdf.Document) -> bool:
    """True if the PDF has no pages, or lists a page that isn't in the file.

    That is how a PDF that was cut off early looks once PyMuPDF has repaired it.
    """
    if document.page_count == 0:
        return True
    for number in range(document.page_count):
        try:
            page_object = document.xref_object(document.page_xref(number), compressed=True)
        except RuntimeError:  # past the end of the file, or cut off halfway
            return True
        if not page_object.startswith("<<"):  # "null": the number is known, the page is gone
            return True
    return False


def _save(document: pymupdf.Document, target: Path) -> None:
    """Save the scrubbed PDF, or raise UnreadablePdf if it was cut off too early."""
    try:
        document.save(target, garbage=4, deflate=True, clean=True)
    except (ValueError, pymupdf.mupdf.FzErrorArgument):
        # What PyMuPDF raises for no pages, and for a missing page. Both can
        # have other causes too, so look at the pages before blaming the file.
        if _has_lost_pages(document):
            raise UnreadablePdf(_NOT_VALID) from None
        raise


def scrub_pdf(source: Path, target: Path, scrubber: TextScrubber) -> FileResult:
    """Scrub one PDF from source into target."""
    result = FileResult()
    document = _open_pdf(source)
    try:
        if document.needs_pass:
            raise UnreadablePdf("this PDF is password-protected. Open it with its password, "
                                "save a copy without one and try again")

        text_pages, image_only_pages, picture_pages = 0, [], []
        for page in document:
            location = f"page {page.number + 1}"
            chars, directions = _page_chars(page, scrubber.is_own_replacement,
                                            scrubber.ends_in_label)
            has_text = any(box is not None for _, box, _, _ in chars)
            if page.get_images():
                (picture_pages if has_text else image_only_pages).append(page.number + 1)
            text_pages += has_text
            _scrub_form_fields(page, location, scrubber, result)
            _scrub_annotations(page, location, scrubber, result)
            _scrub_links(page, location, scrubber, result)
            _redact_page_text(page, chars, directions, location, scrubber, result)

        if text_pages == 0 and image_only_pages:
            result.skipped = "image-only PDF (needs OCR)"
            return result
        for number in image_only_pages:
            result.warnings.append(f"page {number} is a scanned image with no text; it was NOT scrubbed")
        for number in picture_pages:
            result.warnings.append(f"page {number} has picture(s) that were not checked (needs OCR)")
        attachments = document.embfile_count()
        if attachments:
            result.warnings.append(f"{attachments} attached file(s) inside the PDF were NOT scrubbed")

        _scrub_bookmarks(document, scrubber, result)
        _scrub_properties(document, scrubber, result)
        _scrub_xmp(document, scrubber, result)

        _save(document, target)
    finally:
        document.close()

    _verify(target, result.replacements, scrubber.settings.min_digits,
            scrubber.left_inside, scrubber.left_ssns,
            confirmed_ssns=scrubber.confirmed_ssns)
    return result


# ---------------------------------------------------------------------------
# Page text
# ---------------------------------------------------------------------------

def _page_chars(page, is_own: Callable[[str], bool],
                ends_in_label: Callable[[str], bool] = lambda text: False
                ) -> Tuple[List[_Char], Dict[int, _Direction]]:
    """Every character on the page in reading order, with its position.

    is_own  is_own(text) -> True if a whole line is replacement text this
            tool wrote (TextScrubber.is_own_replacement)
    ends_in_label  ends_in_label(text) -> True if a number right after text
            would be labelled by it (TextScrubber.ends_in_label)

    Returns the characters, and which way each line runs, by line id.

    Lines are separated by a "\\n" entry with no box, so the joined text keeps
    line breaks (a keyword at the end of one line still marks a number at the
    start of the next).
    """
    lines: List[_Line] = []
    own_lines: List[_Line] = []
    data = page.get_text("rawdict", flags=_TEXT_FLAGS, sort=True)
    for block in data["blocks"]:
        if block.get("type") != 0:
            continue  # image block
        above: Optional[_Line] = None  # the line before, in this block
        for raw_line in block["lines"]:
            line_id = len(lines) + 1
            chars = [(ch["c"], pymupdf.Rect(ch["bbox"]), span["size"], line_id)
                     for span in raw_line["spans"] for ch in span["chars"]]
            line = _Line(line_id, raw_line["dir"], chars, above=above)
            if above is not None:
                above.below = line
            above = line
            lines.append(line)
            text = line.text().strip()
            if text and is_own(text):
                own_lines.append(line)

    if own_lines:
        _put_in_place(own_lines, lines, ends_in_label)
    ordered: List[_Char] = []
    for line in _in_order(lines):
        ordered.extend(line.chars)
        ordered.append(("\n", None, 0.0, line.line_id))
    return ordered, {line.line_id: line.direction for line in lines}


def _in_order(lines: List[_Line]) -> Iterator[_Line]:
    """The lines in the order they are read, after _put_in_place."""
    # Lines that go before another one are given there, not in their old place.
    placed = {id(first) for line in lines for first in line.before}
    waiting = [line for line in reversed(lines) if not line.moved and id(line) not in placed]
    while waiting:
        line = waiting.pop()
        if line.before:
            # First those that go before it, then the line itself.
            waiting.append(line)
            waiting.extend(reversed(line.before))
            line.before = []  # so that the line itself is next time around
        else:
            yield line


class _Rows:
    """Finds the horizontal lines that start or end in the same row as a box.

    It holds the lines' numbers by height on the page, so a page full of
    replacements isn't searched from top to bottom for each one.
    """

    def __init__(self, lines: List[_Line]):
        self._lines = {line.line_id: line for line in lines}
        visible = [line for line in lines if line.is_horizontal and line.first_box()]
        boxes = [box for line in visible for box in (line.first_box(), line.last_box())]
        low = min((box.y0 for box in boxes), default=0.0)
        high = max((box.y1 for box in boxes), default=0.0)
        self._starts = SpanIndex(low, high, 1000)
        self._ends = SpanIndex(low, high, 1000)
        for line in visible:
            first = line.first_box()
            self._starts.add(first.y0, first.y1, line.line_id)
            self.note_end(line)

    def note_end(self, line: _Line) -> None:
        """Note where a line ends; again after text was added to it."""
        last = line.last_box()
        self._ends.add(last.y0, last.y1, line.line_id)

    def _near(self, index: SpanIndex, own: _Line) -> List[_Line]:
        """The lines near own's row in one index, in page order, without own."""
        first = own.first_box()
        numbers = {n for part in index.near(first.y0, first.y1) for n in part}
        found = [self._lines[n] for n in sorted(numbers)]
        return [line for line in found if line is not own and not line.moved]

    def starting_near(self, own: _Line) -> List[_Line]:
        """Lines whose first character may be in own's row."""
        return self._near(self._starts, own)

    def ending_near(self, own: _Line) -> List[_Line]:
        """Lines whose last character may be in own's row."""
        return self._near(self._ends, own)


def _put_in_place(own_lines: List[_Line], lines: List[_Line],
                  ends_in_label: Callable[[str], bool]) -> None:
    """Move replacement text to where a reader sees it; changes the lines.

    own_lines      the lines (all in lines) that are replacement text
    ends_in_label  as for _page_chars

    Each joins the line it is drawn in, if there is text to its left. If it
    starts its row, it goes just before the next text in that row. Otherwise
    "Account Number / Check No / ACCT4 / 100392" would be read as "Check No,
    100392, ACCT4", or a number would follow the wrong heading. Only
    horizontal text is moved, and never to between a label and the number
    under it (see KEY RULES).
    """
    rows = _Rows(lines)
    # Right to left: with two replacements in one row, the left one would
    # otherwise be placed first and the right one could land before it.
    for own in sorted(own_lines, key=lambda line: line.first_box().x0, reverse=True):
        if not own.is_horizontal:
            continue
        home = _home_of(own, rows.ending_near(own))
        if home is not None:
            line, index = home
            if (not line.text(index).strip()
                    and _is_labelled_pair(line, line.below, ends_in_label)):
                continue
            # One space each side, so it never joins up with its neighbours.
            space: _Char = (" ", None, 0.0, line.line_id)
            joined = [(char, box, size, line.line_id) for char, box, size, _ in own.chars]
            line.chars[index:index] = [space, *joined, space]
            own.moved = True
            rows.note_end(line)
            continue
        right = _line_right_of(own, rows.starting_near(own))
        if right is not None and not _is_labelled_pair(right.above, right, ends_in_label):
            right.before.append(own)


def _is_labelled_pair(label: Optional[_Line], value: Optional[_Line],
                      ends_in_label: Callable[[str], bool]) -> bool:
    """True if label is a line such as "Account Number" and value a number.

    Both are neighbours in one block, or None where the block begins or ends.
    """
    if label is None or value is None:
        return False
    first_word = value.text().split()[:1]
    return (bool(first_word) and any(ch.isdigit() for ch in first_word[0])
            and ends_in_label(label.text()))


def _same_row(a: pymupdf.Rect, b: pymupdf.Rect) -> bool:
    """True if two boxes overlap by at least half the smaller one's height."""
    return min(a.y1, b.y1) - max(a.y0, b.y0) >= 0.5 * min(a.height, b.height)


def _home_of(own: _Line, nearby: List[_Line]) -> Optional[Tuple[_Line, int]]:
    """The line replacement text belongs in, and where in it, or None.

    That is right after the nearest visible character to its left in the same
    row. nearby holds the lines that may end in that row.
    """
    first = own.first_box()
    home, nearest = None, 0.0
    for line in nearby:
        # From the line's end back to the first character left of own.
        for index in range(len(line.chars) - 1, -1, -1):
            char, box, _, _ = line.chars[index]
            if box is None or char.isspace():
                continue
            if not _same_row(box, first):
                break  # another row
            if box.x1 <= first.x0 + 1:  # 1 pt of slack for rounding
                if home is None or box.x1 > nearest:
                    home, nearest = (line, index + 1), box.x1
                break
    return home


def _line_right_of(own: _Line, nearby: List[_Line]) -> Optional[_Line]:
    """The nearest line that starts to the right of own in its row, or None.

    nearby holds the lines that may start in that row.
    """
    first = own.first_box()
    best, best_left = None, 0.0
    for line in nearby:
        box = line.first_box()
        if not _same_row(box, first) or box.x0 <= first.x0:
            continue
        if best is None or box.x0 < best_left:
            best, best_left = line, box.x0
    return best


def _redact_page_text(page, chars: List[_Char], directions: Dict[int, _Direction],
                      location: str, scrubber: TextScrubber, result: FileResult) -> None:
    """Find sensitive values in the page text and redact them.

    chars, directions  what _page_chars returned for this page
    """
    text = "".join(c for c, _, _, _ in chars)
    columns, cell_starts = page_layout(chars, directions, scrubber.settings)
    planned = scrubber.plan(text, location, columns=columns, cell_starts=cell_starts)
    if not planned:
        return

    for start, end, new_text, record in planned:
        # Group the finding's character boxes by line: one redaction per line.
        lines = {}
        for _, box, size, line_id in chars[start:end]:
            if box is None:
                continue
            rect, max_size = lines.get(line_id, (pymupdf.Rect(box), size))
            lines[line_id] = (rect | box, max(max_size, size))
        for index, (rect, size) in enumerate(lines.values()):
            # The replacement text goes in the first line's box only.
            label = new_text if index == 0 else ""
            page.add_redact_annot(rect, text=label, fontname="helv",
                                  fontsize=_fitting_size(label, rect, size),
                                  fill=(1, 1, 1), text_color=(0, 0, 0))
        result.replacements.append(record)

    # Remove the text under every redaction box on this page.
    page.apply_redactions()


def _fitting_size(text: str, rect: pymupdf.Rect, size: float) -> float:
    """Font size that makes text fit the box width (never larger than size).

    PyMuPDF silently drops replacement text that doesn't fit, so shrink it.
    """
    if not text:
        return size or 8
    size = size or rect.height * 0.8
    width = pymupdf.get_text_length(text, fontname="helv", fontsize=size)
    if width > rect.width > 0:
        size = size * rect.width / width * 0.95
    return max(size, 1.0)


# ---------------------------------------------------------------------------
# Text that lives outside the page content
# ---------------------------------------------------------------------------

def _scrub_form_fields(page, location: str, scrubber: TextScrubber, result: FileResult) -> None:
    """Scrub form-field names and the values typed into them."""
    for widget in page.widgets():
        changed = False
        # The field's own name can hold a value too ("SSN 123-45-6789").
        name, records = scrubber.scrub(widget.field_name or "", f"{location}, form field name")
        if records:
            widget.field_name = name
            result.replacements.extend(records)
            changed = True
        name = name or "field"
        value = widget.field_value
        if isinstance(value, str) and value:
            new_value, records = scrubber.scrub(value, f"{location}, form field '{name}'",
                                                column_header=name)
            if records:
                widget.field_value = new_value
                result.replacements.extend(records)
                changed = True
        if changed:
            widget.update()


def _scrub_annotations(page, location: str, scrubber: TextScrubber, result: FileResult) -> None:
    """Scrub the note text, author (title) and subject of comments/sticky notes."""
    for annot in page.annots():
        info = annot.info
        changes = {}
        for key in ("content", "title", "subject"):
            value = info.get(key, "")
            if value:
                new_value, records = scrubber.scrub(value, f"{location}, comment {key}")
                if records:
                    changes[key] = new_value
                    result.replacements.extend(records)
        if changes:
            annot.set_info(**changes)
            annot.update()


def _scrub_links(page, location: str, scrubber: TextScrubber, result: FileResult) -> None:
    """Scrub web addresses of links (e.g. https://x/?ssn=123-45-6789)."""
    for link in page.get_links():
        uri = link.get("uri")
        if not uri:
            continue
        new_uri, records = scrubber.scrub(uri, f"{location}, link")
        if records:
            link["uri"] = new_uri
            page.update_link(link)
            result.replacements.extend(records)


def _scrub_bookmarks(document, scrubber: TextScrubber, result: FileResult) -> None:
    """Scrub bookmark (outline) titles."""
    toc = document.get_toc(simple=False)
    changed = False
    for entry in toc:
        new_title, records = scrubber.scrub(entry[1], "bookmarks")
        if records:
            entry[1] = new_title
            result.replacements.extend(records)
            changed = True
    if changed:
        document.set_toc(toc)


def _scrub_properties(document, scrubber: TextScrubber, result: FileResult) -> None:
    """Scrub document properties (title, author, subject, keywords, ...)."""
    metadata = dict(document.metadata or {})
    changed = False
    for key, value in metadata.items():
        if not isinstance(value, str) or not value or key in ("format", "encryption"):
            continue
        new_value, records = scrubber.scrub(value, f"document properties ({key})")
        if records:
            metadata[key] = new_value
            result.replacements.extend(records)
            changed = True
    if changed:
        metadata.pop("format", None)
        metadata.pop("encryption", None)
        document.set_metadata(metadata)


def _scrub_xmp(document, scrubber: TextScrubber, result: FileResult) -> None:
    """Scrub the XML copy of the document properties (XMP metadata).

    Always checked, not only when the plain properties changed: XMP can
    hold values the plain properties don't. Raises UnreadablePdf if the PDF
    says it has XMP but the XMP isn't there, as in a file cut off early.
    """
    try:
        xmp = document.get_xml_metadata()
    except pymupdf.mupdf.FzErrorFormat:  # "object is not a stream"
        raise UnreadablePdf(_NOT_VALID) from None
    if not xmp:
        return
    new_xmp, records = scrubber.scrub(xmp, "document properties (XMP)")
    if records:
        document.set_xml_metadata(new_xmp)
        result.replacements.extend(records)


# ---------------------------------------------------------------------------
# Safety check
# ---------------------------------------------------------------------------

def _verify(target: Path, replacements: List[Replacement], min_digits: int,
            left_inside: Iterable[str] = (), left_ssns: Iterable[str] = (),
            confirmed_ssns: AbstractSet[str] = frozenset()) -> None:
    """Re-read the saved PDF; fail if anything sensitive is still readable.

    Reads page text, form fields, comments (text, author, subject), link
    addresses, bookmarks, properties and XMP, and applies the shared rule
    (scrubber/safety.py): no replaced value and no SSN-shaped number may be
    left. On failure the output is deleted, so an unsafe file never reaches
    the output folder. The error message never contains the value.
    Attached files are not read (a warning already names them).
    """
    document = pymupdf.open(target)
    try:
        strings = [page.get_text("text", flags=_TEXT_FLAGS) for page in document]
        strings += [str(v) for v in (document.metadata or {}).values()]
        strings += [document.get_xml_metadata() or ""]
        strings += [entry[1] for entry in document.get_toc()]
        for page in document:
            for widget in page.widgets():
                strings.append(widget.field_name or "")
                if isinstance(widget.field_value, str):
                    strings.append(widget.field_value)
            for annot in page.annots():
                strings += [annot.info.get(k, "") for k in ("content", "title", "subject")]
            strings += [link.get("uri") or "" for link in page.get_links()]
    finally:
        document.close()

    def blanked(numbers: Set[str]) -> Optional[List[str]]:
        """The same texts without numbers left on purpose, None if there are none."""
        blank = blanker(numbers)
        return [blank(s) for s in strings] if numbers else None

    reason = leftover_reason(strings, replacements, min_digits,
                             blanked({*left_inside, *left_ssns}), blanked(set(left_ssns)),
                             confirmed_ssns=confirmed_ssns)
    if reason:
        target.unlink()
        raise ValueError(f"safety check failed: {reason}; output not written")
