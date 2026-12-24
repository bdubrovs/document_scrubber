"""
Scrubs Word documents (.docx), including Google Docs downloaded as .docx.

WHERE IT SITS
    Called by cli.py through handlers.handler_for() for .docx files.

DATA FLOW
    A .docx is a zip of XML parts. Each entry is copied to the output, after:
      1. Paragraph text (body, headers, footers, footnotes, endnotes,
         comments, the glossary): each paragraph's pieces are joined and
         scrubbed as one string, and the changes written back into the pieces.
      2. Every XML part (including the ones above): every remaining text node
         and attribute is scrubbed on its own. This covers field codes,
         hyperlink targets, form-field defaults, picture alt text, document
         properties (core, app, custom), content-control data (customXml),
         charts and SmartArt.
      3. Embedded Excel/Word files are scrubbed with their own handlers.
         Other embedded objects, pictures and unrecognised parts (such as an
         embedded HTML chunk) can't be edited. Embedded HTML/RTF/text chunks
         fail the whole file (they may be encoded, so they can't be searched
         reliably). Other unrecognised parts get a warning, and fail the file
         if they visibly hold sensitive text. The page-1
         thumbnail picture is dropped, since it shows the original text.
    Finally the saved file is re-read part by part (office_zip.verify_output);
    if anything sensitive is still readable, the output is deleted.

KEY RULES
    * Word often splits one number across pieces ("Acct 1234" bold + "5678"
      plain). The replacement goes into the piece where the number starts
      and the rest of the number is cut from later pieces, so formatting of
      the surrounding text is kept.
    * Tabs and line breaks join as a space/newline, and Word's non-breaking
      hyphen as "-", so "SSN<tab>345-67-8901" reads as "SSN 345-67-8901".
      If a number contains such a marker, the marker element is removed.
    * Tracked changes are scrubbed twice: the text as it reads with changes
      accepted, and as it read before (deleted text is still in the file).
    * Table cells use the cell in the same column of their header row as a
      hint. tables.py finds that row: usually the first, or a lower one when
      title rows come first.
"""

from __future__ import annotations

import re
import tempfile
import zipfile
from pathlib import Path, PurePosixPath
from typing import Dict, List, Optional, Tuple

from lxml import etree

from scrubber.handlers import FileResult
from scrubber.handlers.office_zip import (
    check_zip_limits,
    is_xml_part,
    safe_parser,
    scrub_xml_part,
    verify_output,
)
from scrubber.scrub import Replacement, TextScrubber
from scrubber.tables import header_rows

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"

# Parts holding paragraphs, and the report label for each.
_PARAGRAPH_PARTS = re.compile(
    r"^word/(glossary/)?(document|header\d*|footer\d*|footnotes|endnotes|comments)\.xml$")

# Elements holding paragraph text, and markers that stand for a character.
_TEXT_TAGS = (W + "t", W + "delText")
# Field codes (HYPERLINK "...", MERGEFIELD ...), often split over several runs.
_FIELD_TAG = W + "instrText"
_MARKERS = {W + "tab": " ", W + "br": "\n", W + "cr": "\n",
            W + "noBreakHyphen": "-", W + "softHyphen": ""}

# Text inside these is only in one "view" of a tracked change.
_INSERTED = (W + "ins", W + "moveTo")
_DELETED = (W + "moveFrom",)


class _Piece:
    """One piece of a paragraph's text: a w:t/w:delText element or a marker.

    Markers (tab, break, non-breaking hyphen) stand for fixed text; they are
    never edited, only removed when a replacement covers them.
    """

    def __init__(self, element):
        self.element = element
        self.is_marker = element.tag in _MARKERS
        self.text = _MARKERS[element.tag] if self.is_marker else (element.text or "")


# Embedded documents inside embedded documents: how deep we follow them.
MAX_EMBED_DEPTH = 3

# Binary parts that never hold document text (fonts), copied silently.
_KNOWN_BINARY = ("word/fonts/",)

# The page-1 preview picture Word saves; it shows the original text, so it
# is left out of the output (with its relationship).
_THUMBNAIL = re.compile(r"^docProps/thumbnail\.\w+$", re.IGNORECASE)


def scrub_docx(source: Path, target: Path, scrubber: TextScrubber, depth: int = 0) -> FileResult:
    """Scrub one .docx from source into target.

    depth counts how many documents this one is embedded in (0 for a file
    the user gave us); see MAX_EMBED_DEPTH.
    """
    check_zip_limits(source)
    result = FileResult()
    pictures = 0
    with zipfile.ZipFile(source) as zin, zipfile.ZipFile(target, "w") as zout:
        thumbnails = [n for n in zin.namelist() if _THUMBNAIL.match(n)]
        _refuse_text_chunks(zin)
        for info in zin.infolist():
            data = zin.read(info)
            name = info.filename
            if name in thumbnails:
                continue  # dropped: a picture of the unscrubbed first page
            if name == "_rels/.rels" and thumbnails:
                data = _drop_relationships(data, thumbnails)
            if is_xml_part(name):
                data = _scrub_xml(name, data, scrubber, result)
            elif name.startswith("word/embeddings/"):
                data = _scrub_embedded(name, data, scrubber, result, target.parent, depth)
            elif name.startswith("word/media/"):
                pictures += 1
            elif not name.startswith(_KNOWN_BINARY) and not name.endswith("/"):
                _check_unrecognised(name, data, scrubber)
                result.warnings.append(f"part {name} was copied without being checked")
            # Same name, date and compression as the original entry.
            zout.writestr(info, data)
    if pictures:
        result.warnings.append(f"{pictures} picture(s) were not checked (text in images needs OCR)")
    verify_output(target, result.replacements, scrubber)
    return result


def _scrub_xml(name: str, data: bytes, scrubber: TextScrubber, result: FileResult) -> bytes:
    """Paragraph pass (for paragraph parts), then the every-node pass."""
    match = _PARAGRAPH_PARTS.match(name)
    if match:
        label = ("glossary " if match.group(1) else "") + (
            "body" if match.group(2) == "document" else match.group(2))
        data = _scrub_paragraphs(data, label, scrubber, result)
    elif W[1:-1].encode() in data:
        # A Word part with an unusual name (some tools save the body as
        # word/document2.xml): still run the paragraph pass, labelled by name,
        # so paragraph text is never skipped by both passes.
        data = _scrub_paragraphs(data, name, scrubber, result)
    return scrub_xml_part(data, name, scrubber, result.replacements,
                          skip_tags=(*_TEXT_TAGS, _FIELD_TAG))


# Embedded HTML/RTF/text "chunks" (w:altChunk) that Word shows as body text.
_CHUNK_RELATIONSHIP = "/aFChunk"
_CHUNK_SUFFIXES = (".mht", ".mhtml", ".htm", ".html", ".xhtml", ".txt", ".rtf")


def _refuse_text_chunks(archive: zipfile.ZipFile) -> None:
    """Fail the file if it holds an embedded HTML/RTF/text chunk.

    Word shows these chunks (w:altChunk) as ordinary body text, but they can
    be encoded (base64, quoted-printable, UTF-16) in ways we can neither
    reliably search nor safely edit. Rather than risk copying an SSN through,
    the whole file is refused (fail-closed). A chunk is recognised by the
    relationship that points to it or by its file extension.
    """
    chunks = {n for n in archive.namelist() if n.lower().endswith(_CHUNK_SUFFIXES)}
    for name in archive.namelist():
        if not name.endswith(".rels"):
            continue
        root = etree.fromstring(archive.read(name), safe_parser())
        # word/_rels/document.xml.rels -> targets are relative to word/
        base = PurePosixPath(name).parent.parent
        for rel in root:
            if (rel.get("Type") or "").endswith(_CHUNK_RELATIONSHIP) and rel.get("TargetMode") != "External":
                target = rel.get("Target") or ""
                chunks.add(target.lstrip("/") if target.startswith("/") else str(base / target))
    if chunks:
        raise ValueError(f"embedded HTML/RTF chunk {sorted(chunks)[0]} can't be scrubbed safely; "
                         f"output not written")


def _check_unrecognised(name: str, data: bytes, scrubber: TextScrubber) -> None:
    """Refuse the file if a part we can't edit visibly holds sensitive text.

    Unrecognised parts and embedded objects other than Excel/Word files
    can't be edited safely, so they are copied as they are. Their bytes are
    read as text and searched: if anything that must be replaced shows, the
    whole file fails instead of leaking it (fail-closed). Suspected accounts
    are listed like anywhere else. Long numbers with no label are not: binary
    data is full of digits that mean nothing.
    """
    # Read the bytes three ways: one byte per character, and as UTF-16 at
    # both byte offsets (Office binary objects store text as UTF-16).
    readings = [data.decode("latin-1"),
                data.decode("utf-16-le", errors="replace"),
                data[1:].decode("utf-16-le", errors="replace")]
    # Every reading, even after a hit, so nothing suspected is left out.
    planned = [scrubber.plan(text, f"part {name}", unlabelled=False) for text in readings]
    if any(planned):
        raise ValueError(f"part {name} holds sensitive text that can't be scrubbed; "
                         f"output not written")


def _drop_relationships(data: bytes, targets: List[str]) -> bytes:
    """Remove package relationships pointing at the given (dropped) parts."""
    root = etree.fromstring(data, safe_parser())
    for rel in list(root):
        target = (rel.get("Target") or "").lstrip("/")
        if target in targets:
            root.remove(rel)
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)


# ---------------------------------------------------------------------------
# Paragraph text
# ---------------------------------------------------------------------------

def _scrub_paragraphs(data: bytes, label: str, scrubber: TextScrubber, result: FileResult) -> bytes:
    """Scrub every paragraph in one XML part; return the new XML bytes."""
    root = etree.fromstring(data, safe_parser())
    tables = list(root.iter(W + "tbl"))
    header_cache: Dict[int, Tuple[List[List[str]], List[Optional[int]]]] = {}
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
            location = (f"{label}, table {tables.index(table) + 1}, "
                        f"row {row_index + 1}, cell {col_index + 1}")
            header = _column_header(table, row_index, col_index, header_cache, scrubber)

        # View 1: the text with tracked changes accepted. View 2: the text as
        # it was before (only differs when the paragraph has tracked changes).
        # View 3: the paragraph's field codes joined, since Word splits one
        # code over several runs ('?ssn=123-45-' + '6789"').
        for view in ("accepted", "original", "fields"):
            pieces = _pieces(paragraph, view)
            text = "".join(piece.text for piece in pieces)
            planned = scrubber.plan(text, location, column_header=header)
            if planned:
                _apply(pieces, planned)
                result.replacements.extend(record for *_, record in planned)
                changed = True

    if not changed:
        return data  # untouched parts are copied byte-for-byte
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)


def _pieces(paragraph, view: str) -> List[_Piece]:
    """The text pieces and markers that belong to this paragraph, in order.

    view "accepted": leaves out deleted text (w:delText, w:moveFrom).
    view "original": leaves out inserted text (w:ins, w:moveTo).
    view "fields":   only field-code text (w:instrText).
    Text-box paragraphs nested inside this one are left out; they are
    handled on their own turn.
    """
    pieces = []
    tags = (_FIELD_TAG,) if view == "fields" else (*_TEXT_TAGS, *_MARKERS)
    for element in paragraph.iter(*tags):
        if next(element.iterancestors(W + "p"), None) is not paragraph:
            continue
        if view == "fields":
            pieces.append(_Piece(element))
            continue
        ancestors = {a.tag for a in element.iterancestors()}
        if view == "accepted" and (element.tag == W + "delText" or ancestors & set(_DELETED)):
            continue
        if view == "original" and ancestors & set(_INSERTED):
            continue
        pieces.append(_Piece(element))
    return pieces


def _apply(pieces: List[_Piece], planned: List) -> None:
    """Write replacements back into one paragraph's pieces.

    planned holds (start, end, new_text, record) positions in the joined text.
    Each replacement goes into the text piece where it starts; the rest of
    the original is cut from later pieces, and markers it covers are removed.
    Working from the last replacement to the first keeps earlier positions
    valid.
    """
    texts = [piece.text for piece in pieces]
    spans = []  # where each piece starts and ends in the joined text
    position = 0
    for text in texts:
        spans.append((position, position + len(text)))
        position += len(text)

    removed = set()
    for start, end, new_text, _ in reversed(planned):
        for i, (text_start, text_end) in enumerate(spans):
            if text_end <= start or text_start >= end:
                continue  # this piece isn't part of the value
            if pieces[i].is_marker:
                removed.add(i)  # e.g. a non-breaking hyphen inside an SSN
                continue
            local_start = max(start, text_start) - text_start
            local_end = min(end, text_end) - text_start
            insert = new_text if text_start <= start < text_end else ""
            texts[i] = texts[i][:local_start] + insert + texts[i][local_end:]

    for i, (piece, text) in enumerate(zip(pieces, texts)):
        if i in removed:
            piece.element.getparent().remove(piece.element)
        elif not piece.is_marker and piece.element.text != text:
            piece.element.text = text
            piece.element.set(XML_SPACE, "preserve")  # keep leading/trailing spaces


def _table_cell(paragraph) -> Optional[Tuple[object, int, int]]:
    """Return (table, row index, column index) if paragraph is in a table cell."""
    cell = next(paragraph.iterancestors(W + "tc"), None)
    if cell is None:
        return None
    row = cell.getparent()
    table = row.getparent()
    if row.tag != W + "tr" or table.tag != W + "tbl":
        return None  # unusual nesting (e.g. content controls); treat as body text
    return table, table.findall(W + "tr").index(row), row.findall(W + "tc").index(cell)


def _column_header(table, row_index: int, col_index: int, cache: Dict,
                   scrubber: TextScrubber) -> str:
    """Text of the header cell above a table cell, or "" if there is none.

    cache holds, per table, its cell texts and the header row of each row.
    Both are worked out at the table's first cell, before anything in it has
    changed.
    """
    if id(table) not in cache:
        grid = [["".join(t.text or "" for t in cell.iter(W + "t"))
                 for cell in row.findall(W + "tc")] for row in table.findall(W + "tr")]
        cache[id(table)] = grid, header_rows(grid, scrubber)
    grid, header_of = cache[id(table)]
    header_index = header_of[row_index]
    if header_index is None or col_index >= len(grid[header_index]):
        return ""
    return grid[header_index][col_index]


# ---------------------------------------------------------------------------
# Embedded files
# ---------------------------------------------------------------------------

def _scrub_embedded(name: str, data: bytes, scrubber: TextScrubber, result: FileResult,
                    work_folder: Path, depth: int) -> bytes:
    """Scrub an embedded .xlsx/.docx with its own handler; warn for anything else.

    Embedded workbooks hold the data behind charts and pasted tables, so they
    can carry the same numbers as the document. The unscrubbed copy is
    written next to the output (inside the run's private staging folder,
    which is always removed), never to the system temp folder. Documents
    nested deeper than MAX_EMBED_DEPTH are refused rather than copied.
    """
    from scrubber.handlers.excel_handler import scrub_xlsx  # avoid an import cycle

    suffix = PurePosixPath(name).suffix.lower()
    handlers = {".xlsx": scrub_xlsx, ".docx": scrub_docx}
    if suffix not in handlers:
        # Can't be edited; fail the file if it visibly holds sensitive text.
        _check_unrecognised(name, data, scrubber)
        result.warnings.append(f"embedded object {PurePosixPath(name).name} was NOT scrubbed")
        return data
    if depth >= MAX_EMBED_DEPTH:
        raise ValueError("embedded documents are nested too deeply to process safely")
    with tempfile.TemporaryDirectory(prefix=".embedded-", dir=work_folder) as folder:
        source, target = Path(folder) / f"in{suffix}", Path(folder) / f"out{suffix}"
        source.write_bytes(data)
        prefix = f"embedded {PurePosixPath(name).name}: "
        with scrubber.within(prefix):
            if suffix == ".docx":
                inner = scrub_docx(source, target, scrubber, depth + 1)
            else:
                inner = handlers[suffix](source, target, scrubber)
        result.replacements.extend(
            Replacement(r.kind, r.original, r.replacement, prefix + r.location)
            for r in inner.replacements)
        result.warnings.extend(prefix + w for w in inner.warnings)
        return target.read_bytes()
