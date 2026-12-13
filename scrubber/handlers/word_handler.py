"""
Scrubs Word documents (.docx), including Google Docs downloaded as .docx.

WHERE IT SITS
    Called by cli.py through handlers.handler_for() for .docx files.

DATA FLOW
    A .docx is a zip of XML files. We copy every zip entry to the output
    unchanged, except the parts that hold document text:
        word/document.xml    body (paragraphs, tables, text boxes)
        word/header*.xml     headers
        word/footer*.xml     footers
        word/footnotes.xml, word/endnotes.xml, word/comments.xml
        docProps/core.xml    title, author, subject and similar properties
    In each part, every paragraph's text pieces (w:t, and w:delText for
    tracked deletions) are joined, scrubbed as one string, and the changes
    are written back into the pieces.

KEY RULES
    * Word often splits one number across several pieces ("Acct 1234" bold +
      "5678" plain). Scrubbing the joined paragraph text catches it; the
      replacement goes into the piece where the number starts and the rest
      of the number is removed from the following pieces, so formatting of
      surrounding text is kept.
    * Table cells below the first row use the first row's cell in the same
      column as a header hint ("Account Number" marks the column).
    * Tracked deletions are scrubbed too: deleted text is still inside the file.
    * XML is parsed with entity expansion and network access turned off, and
      zip entries above MAX_PART_BYTES are refused (protects against
      malicious "zip bomb" or "XML bomb" files).
"""

from __future__ import annotations

import re
import zipfile
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from lxml import etree

from scrubber.handlers import FileResult
from scrubber.scrub import TextScrubber

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"

# Zip parts holding body text, and the label used for them in the report.
_TEXT_PARTS = re.compile(r"^word/(document|header\d*|footer\d*|footnotes|endnotes|comments)\.xml$")
_PROPERTIES_PART = "docProps/core.xml"

# Largest single zip entry we will read (uncompressed).
MAX_PART_BYTES = 200 * 1024 * 1024


def _safe_parser() -> etree.XMLParser:
    """An XML parser that never expands entities or fetches anything."""
    return etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=False,
                           load_dtd=False, dtd_validation=False)


def scrub_docx(source: Path, target: Path, scrubber: TextScrubber) -> FileResult:
    """Scrub one .docx from source into target."""
    result = FileResult()
    with zipfile.ZipFile(source) as zin, zipfile.ZipFile(target, "w") as zout:
        for info in zin.infolist():
            if info.file_size > MAX_PART_BYTES:
                raise ValueError(f"{info.filename} is too large to process safely")
            data = zin.read(info)
            match = _TEXT_PARTS.match(info.filename)
            if match:
                data = _scrub_text_part(data, match.group(1), scrubber, result)
            elif info.filename == _PROPERTIES_PART:
                data = _scrub_properties(data, scrubber, result)
            # Same name, date and compression as the original entry.
            zout.writestr(info, data)
    return result


# ---------------------------------------------------------------------------
# Body, header, footer, notes and comments parts
# ---------------------------------------------------------------------------

def _scrub_text_part(data: bytes, part: str, scrubber: TextScrubber, result: FileResult) -> bytes:
    """Scrub every paragraph in one XML part; return the new XML bytes."""
    root = etree.fromstring(data, _safe_parser())
    label = "body" if part == "document" else part
    tables = list(root.iter(W + "tbl"))
    header_cache: Dict[Tuple[int, int], str] = {}
    paragraph_number = 0
    changed = False

    for paragraph in root.iter(W + "p"):
        cell = _table_cell(paragraph)
        if cell is None:
            paragraph_number += 1
            location = f"{label}, paragraph {paragraph_number}"
            header = ""
        else:
            table, row_index, col_index = cell
            table_number = tables.index(table) + 1
            location = f"{label}, table {table_number}, row {row_index + 1}, cell {col_index + 1}"
            header = _column_header(table, row_index, col_index, header_cache) if row_index > 0 else ""

        pieces = _text_pieces(paragraph)
        text = "".join(piece.text or "" for piece in pieces)
        planned = scrubber.plan(text, location, column_header=header)
        if planned:
            _apply(pieces, planned)
            result.replacements.extend(record for *_, record in planned)
            changed = True

    if not changed:
        return data  # untouched parts are copied byte-for-byte
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)


def _text_pieces(paragraph) -> List:
    """The w:t / w:delText elements that belong to this paragraph itself.

    Text boxes put whole paragraphs inside a paragraph; their text belongs to
    the inner paragraph (handled on its own turn), so it's left out here.
    """
    pieces = []
    for element in paragraph.iter(W + "t", W + "delText"):
        owner = next(element.iterancestors(W + "p"), None)
        if owner is paragraph:
            pieces.append(element)
    return pieces


def _apply(pieces: List, planned: List) -> None:
    """Write replacements back into the text pieces of one paragraph.

    planned holds (start, end, new_text, record) positions in the joined text.
    Each replacement goes into the piece where it starts; the rest of the
    original number is cut out of any later pieces it spills into. Working
    from the last replacement to the first keeps all earlier positions valid.
    """
    texts = [piece.text or "" for piece in pieces]
    # Where each piece starts and ends in the joined text, before any change.
    spans = []
    position = 0
    for text in texts:
        spans.append((position, position + len(text)))
        position += len(text)

    for start, end, new_text, _ in reversed(planned):
        for i, (text_start, text_end) in enumerate(spans):
            if text_end <= start or text_start >= end:
                continue  # this piece isn't part of the number
            local_start = max(start, text_start) - text_start
            local_end = min(end, text_end) - text_start
            insert = new_text if text_start <= start < text_end else ""
            texts[i] = texts[i][:local_start] + insert + texts[i][local_end:]

    for piece, text in zip(pieces, texts):
        if piece.text != text:
            piece.text = text
            piece.set(XML_SPACE, "preserve")  # keep leading/trailing spaces


def _table_cell(paragraph) -> Optional[Tuple[object, int, int]]:
    """Return (table, row index, column index) if paragraph is in a table cell."""
    cell = next(paragraph.iterancestors(W + "tc"), None)
    if cell is None:
        return None
    row = cell.getparent()
    table = row.getparent()
    if row.tag != W + "tr" or table.tag != W + "tbl":
        return None  # unusual nesting (e.g. content controls); treat as body text
    rows = table.findall(W + "tr")
    cells = row.findall(W + "tc")
    return table, rows.index(row), cells.index(cell)


def _column_header(table, row_index: int, col_index: int, cache: Dict) -> str:
    """Text of the first-row cell in the same column (cached per table/column)."""
    key = (id(table), col_index)
    if key not in cache:
        first_row = table.find(W + "tr")
        cells = first_row.findall(W + "tc") if first_row is not None else []
        if col_index < len(cells):
            cache[key] = "".join(t.text or "" for t in cells[col_index].iter(W + "t"))
        else:
            cache[key] = ""
    return cache[key]


# ---------------------------------------------------------------------------
# Document properties (title, subject, author, keywords, description)
# ---------------------------------------------------------------------------

def _scrub_properties(data: bytes, scrubber: TextScrubber, result: FileResult) -> bytes:
    """Scrub the text of every element in docProps/core.xml."""
    root = etree.fromstring(data, _safe_parser())
    changed = False
    for element in root.iter():
        if not isinstance(element.tag, str) or not element.text:
            continue
        name = etree.QName(element).localname
        new_text, records = scrubber.scrub(element.text, f"document properties ({name})")
        if records:
            element.text = new_text
            result.replacements.extend(records)
            changed = True
    if not changed:
        return data
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
