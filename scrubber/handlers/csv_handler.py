"""
Scrubs CSV files.

WHERE IT SITS
    Called by cli.py through handlers.handler_for() for .csv files.

DATA FLOW
    bytes -> text (encoding detected) -> rows (delimiter detected)
      -> tables.py finds the header row that applies to each row (usually
         row 1, or a lower one when title rows come first)
      -> every cell scrubbed, with its column's header as a hint ("Account
         Number" marks the whole column)
      -> rows written back with the same encoding, delimiter and line endings

KEY RULES
    * Delimiter: Python's own detection comes first. When it gives up (title
      lines above the table often cause that), the delimiter that splits the
      most lines into equally many cells is used; a comma wins a tie.
    * Encoding: UTF-8 (with or without a byte-order mark) is tried first,
      then Windows-1252, then Latin-1 (which can read any bytes). The output
      uses the same encoding, so special characters survive.
    * Header rows are found before any cell changes, but header texts are read
      from the rows as they are being scrubbed: the report shows the header,
      so a copy taken earlier could print an original number.
    * Quoting may be normalised (fields are quoted only when needed); the
      values themselves are unchanged except for replacements.
"""

from __future__ import annotations

import csv
import io
from collections import Counter
from pathlib import Path
from typing import List, Tuple

from scrubber.handlers import FileResult
from scrubber.scrub import TextScrubber
from scrubber.tables import header_rows

# The delimiters looked for, the preferred one first.
DELIMITERS = ",;\t|"


def _decode(data: bytes) -> Tuple[str, str]:
    """Return (text, encoding name) for CSV bytes.

    A UTF-16/UTF-32 byte-order mark picks that encoding (Excel's "Unicode
    text" export). Other files holding NUL bytes are refused: read one byte
    at a time they would hide every number ("1\x002\x003...").
    """
    # UTF-32 first: its little-endian mark starts with UTF-16's.
    for bom, encoding in ((b"\xff\xfe\x00\x00", "utf-32"), (b"\x00\x00\xfe\xff", "utf-32"),
                          (b"\xff\xfe", "utf-16"), (b"\xfe\xff", "utf-16")):
        if data.startswith(bom):
            try:
                return data.decode(encoding), encoding
            except UnicodeDecodeError:
                raise ValueError(f"file starts like {encoding.upper()} but isn't valid "
                                 f"{encoding.upper()}") from None
    if b"\x00" in data:
        raise ValueError("file holds NUL bytes (an unknown text encoding or not a CSV)")
    for encoding in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return data.decode(encoding), encoding
        except UnicodeDecodeError:
            continue
    raise AssertionError("latin-1 decodes any bytes")  # pragma: no cover


def _detect_dialect(text: str):
    """Guess the delimiter from the first lines; default to a comma."""
    try:
        return csv.Sniffer().sniff(text[:8192], delimiters=DELIMITERS)
    except csv.Error:
        # Title lines above the table often confuse Python's own detection.
        return _most_regular_dialect(text[:8192])


def _most_regular_dialect(sample: str):
    """Pick the delimiter that splits the most lines into equally many cells.

    Each delimiter is scored by how many rows share its most common width
    (rows of a single cell don't count), then by that width. The first in
    DELIMITERS wins a tie, so a comma does; it is also the default when no
    delimiter splits anything.
    """
    best, best_score = csv.excel, (0, 0)
    for delimiter in DELIMITERS:
        # A class rather than an instance, like the Sniffer's own answer.
        dialect = type("Guessed", (csv.excel,), {"delimiter": delimiter})
        rows = csv.reader(io.StringIO(sample, newline=""), dialect)
        widths = Counter(len(row) for row in rows if len(row) > 1)
        # (rows with this width, width): the most rows, then the widest.
        score = max(((count, width) for width, count in widths.items()), default=(0, 0))
        if score > best_score:
            best, best_score = dialect, score
    return best


def _column_name(index: int) -> str:
    """0 -> "A", 25 -> "Z", 26 -> "AA" (spreadsheet-style column letters)."""
    name = ""
    index += 1
    while index:
        index, remainder = divmod(index - 1, 26)
        name = chr(65 + remainder) + name
    return name


def scrub_csv(source: Path, target: Path, scrubber: TextScrubber) -> FileResult:
    """Scrub one CSV file from source into target."""
    data = source.read_bytes()
    had_bom = data.startswith(b"\xef\xbb\xbf")
    text, encoding = _decode(data)
    dialect = _detect_dialect(text)
    line_ending = "\r\n" if "\r\n" in text else "\n"

    rows: List[List[str]] = list(csv.reader(io.StringIO(text, newline=""), dialect))
    header_of = header_rows(rows, scrubber)  # before any cell changes
    result = FileResult()

    for row_index, row in enumerate(rows):
        # The live header row, already scrubbed: never a copy (see KEY RULES).
        header_index = header_of[row_index]
        headers = rows[header_index] if header_index is not None else []
        for col_index, value in enumerate(row):
            # Cells with no header (titles, the header row itself) get no hint.
            header = headers[col_index] if col_index < len(headers) else ""
            label = f" ({header})" if header else ""
            location = f"row {row_index + 1}, column {_column_name(col_index)}{label}"
            new_value, records = scrubber.scrub(value, location, column_header=header)
            if records:
                row[col_index] = new_value
                result.replacements.extend(records)

    out = io.StringIO(newline="")
    writer = csv.writer(out, delimiter=dialect.delimiter, quotechar='"',
                        quoting=csv.QUOTE_MINIMAL, lineterminator=line_ending)
    writer.writerows(rows)

    out_encoding = "utf-8-sig" if had_bom else ("utf-8" if encoding == "utf-8-sig" else encoding)
    target.write_bytes(out.getvalue().encode(out_encoding))
    return result
