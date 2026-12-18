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
    * Pages with no text layer (scanned images) cannot be read without OCR.
      A PDF with no text at all is skipped and not written; otherwise every
      page holding pictures is named in a warning, and so are attached files
      (which are not scrubbed).
    * Password-protected PDFs are refused (we can't read them).
"""

from __future__ import annotations

from pathlib import Path
from typing import List, Optional, Tuple

import pymupdf

from scrubber.handlers import FileResult
from scrubber.safety import leftover_reason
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

        text_pages, image_only_pages, picture_pages = 0, [], []
        for page in document:
            location = f"page {page.number + 1}"
            chars = _page_chars(page)
            has_text = any(box is not None for _, box, _, _ in chars)
            if page.get_images():
                (picture_pages if has_text else image_only_pages).append(page.number + 1)
            text_pages += has_text
            _scrub_form_fields(page, location, scrubber, result)
            _scrub_annotations(page, location, scrubber, result)
            _scrub_links(page, location, scrubber, result)
            _redact_page_text(page, chars, location, scrubber, result)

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

        document.save(target, garbage=4, deflate=True, clean=True)
    finally:
        document.close()

    _verify(target, result.replacements, scrubber.settings.min_digits)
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
    hold values the plain properties don't.
    """
    xmp = document.get_xml_metadata()
    if not xmp:
        return
    new_xmp, records = scrubber.scrub(xmp, "document properties (XMP)")
    if records:
        document.set_xml_metadata(new_xmp)
        result.replacements.extend(records)


# ---------------------------------------------------------------------------
# Safety check
# ---------------------------------------------------------------------------

def _verify(target: Path, replacements: List[Replacement], min_digits: int) -> None:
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
    reason = leftover_reason(strings, replacements, min_digits)
    if reason:
        target.unlink()
        raise ValueError(f"safety check failed: {reason}; output not written")
