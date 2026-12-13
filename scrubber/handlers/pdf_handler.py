"""
Scrubs PDF files with true redaction.

WHERE IT SITS
    Called by cli.py through handlers.handler_for() for .pdf files.

DATA FLOW
    PDF (PyMuPDF)
      -> each page's text, character by character with positions, joined in
         reading order (so a label in one block and its number in the next
         still count as "nearby")
      -> TextScrubber.plan() finds what to replace
      -> a redaction box is placed over each finding (one per text line it
         covers) carrying the replacement text
      -> apply_redactions() REMOVES the original characters from the page,
         then draws the replacement text in their place
      -> form field values, annotation notes, bookmarks and document
         properties are scrubbed as plain text
      -> saved with garbage collection, so no old copy of the text survives
      -> the saved file is re-read, and if any original value can still be
         extracted, the output is deleted and an error raised

KEY RULES
    * This is real removal, not a black box drawn on top: copy/paste or text
      extraction cannot get the original back.
    * Pages with no text layer (scanned images) cannot be read without OCR.
      A PDF with no text at all is skipped and not written; a PDF where only
      some pages are images is written with a warning naming those pages.
    * Password-protected PDFs are refused (we can't read them).
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import List, Optional, Tuple

import pymupdf

from scrubber.handlers import FileResult
from scrubber.scrub import Replacement, TextScrubber

# Read all text, including any outside the visible page area (no clipping),
# so nothing hidden is missed.
_TEXT_FLAGS = pymupdf.TEXT_PRESERVE_WHITESPACE | pymupdf.TEXT_PRESERVE_LIGATURES

# One character of page text: (char, bounding box or None for line breaks,
# font size, line id). Line breaks carry no box.
_Char = Tuple[str, Optional[pymupdf.Rect], float, int]


def scrub_pdf(source: Path, target: Path, scrubber: TextScrubber) -> FileResult:
    """Scrub one PDF from source into target."""
    result = FileResult()
    document = pymupdf.open(source)
    try:
        if document.needs_pass:
            raise ValueError("PDF is password-protected")

        text_pages, image_pages = 0, []
        for page in document:
            location = f"page {page.number + 1}"
            chars = _page_chars(page)
            if not any(box is not None for _, box, _, _ in chars):
                if page.get_images():
                    image_pages.append(page.number + 1)
            else:
                text_pages += 1
            _scrub_form_fields(page, location, scrubber, result)
            _scrub_annotation_notes(page, location, scrubber, result)
            _redact_page_text(page, chars, location, scrubber, result)

        if text_pages == 0 and image_pages:
            result.skipped = "image-only PDF (needs OCR)"
            return result
        for number in image_pages:
            result.warnings.append(f"page {number} is a scanned image with no text; it was NOT scrubbed")

        _scrub_bookmarks(document, scrubber, result)
        _scrub_properties(document, scrubber, result)

        document.save(target, garbage=4, deflate=True, clean=True)
    finally:
        document.close()

    _verify(target, result.replacements)
    return result


# ---------------------------------------------------------------------------
# Page text
# ---------------------------------------------------------------------------

def _page_chars(page) -> List[_Char]:
    """Every character on the page in reading order, with its position.

    Lines are separated by a "\\n" entry with no box, so the joined text keeps
    line breaks (a keyword at the end of one line still marks a number at the
    start of the next).
    """
    chars: List[_Char] = []
    data = page.get_text("rawdict", flags=_TEXT_FLAGS, sort=True)
    line_id = 0
    for block in data["blocks"]:
        if block.get("type") != 0:
            continue  # image block
        for line in block["lines"]:
            line_id += 1
            for span in line["spans"]:
                for ch in span["chars"]:
                    chars.append((ch["c"], pymupdf.Rect(ch["bbox"]), span["size"], line_id))
            chars.append(("\n", None, 0.0, line_id))
    return chars


def _redact_page_text(page, chars: List[_Char], location: str,
                      scrubber: TextScrubber, result: FileResult) -> None:
    """Find sensitive values in the page text and redact them."""
    text = "".join(c for c, _, _, _ in chars)
    planned = scrubber.plan(text, location)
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
    """Scrub the values typed into form fields."""
    for widget in page.widgets():
        value = widget.field_value
        if not isinstance(value, str) or not value:
            continue
        name = widget.field_name or "field"
        new_value, records = scrubber.scrub(value, f"{location}, form field '{name}'",
                                            column_header=name)
        if records:
            widget.field_value = new_value
            widget.update()
            result.replacements.extend(records)


def _scrub_annotation_notes(page, location: str, scrubber: TextScrubber, result: FileResult) -> None:
    """Scrub the note text of comments/sticky notes on the page."""
    for annot in page.annots():
        content = annot.info.get("content", "")
        if not content:
            continue
        new_content, records = scrubber.scrub(content, f"{location}, comment")
        if records:
            annot.set_info(content=new_content)
            annot.update()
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
        # The XML copy of the properties (XMP) may repeat the old values.
        document.del_xml_metadata()


# ---------------------------------------------------------------------------
# Safety check
# ---------------------------------------------------------------------------

def _verify(target: Path, replacements: List[Replacement]) -> None:
    """Re-read the saved PDF; fail if any original value can still be found.

    On failure the output is deleted, so an unsafe file never reaches the
    output folder. The error message never contains the value itself.
    """
    if not replacements:
        return
    document = pymupdf.open(target)
    try:
        pieces = [page.get_text("text", flags=_TEXT_FLAGS) for page in document]
        pieces += [str(v) for v in (document.metadata or {}).values()]
        pieces += [entry[1] for entry in document.get_toc()]
        for page in document:
            pieces += [w.field_value for w in page.widgets() if isinstance(w.field_value, str)]
            pieces += [a.info.get("content", "") for a in page.annots()]
    finally:
        document.close()
    remaining = "\n".join(pieces)
    # Whole-number match only: a removed "12345" must not be confused with
    # the digits inside an unrelated "9123456".
    leftovers = [r for r in replacements
                 if re.search(r"(?<!\d)" + re.escape(r.original) + r"(?!\d)", remaining)]
    if leftovers:
        target.unlink()
        raise ValueError(f"redaction check failed: {len(leftovers)} value(s) still readable; "
                         f"output not written")
