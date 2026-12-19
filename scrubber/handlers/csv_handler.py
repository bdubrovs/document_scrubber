"""
Scrubs CSV files.

WHERE IT SITS
    Called by cli.py through handlers.handler_for() for .csv files.

DATA FLOW
    bytes -> text (encoding detected) -> rows (delimiter detected)
      -> every cell scrubbed; row 1 is the header row, and each cell below
         is scrubbed with its column's header as a hint ("Account Number"
         marks the whole column)
      -> rows written back with the same encoding, delimiter and line endings

KEY RULES
    * Encoding: UTF-8 (with or without a byte-order mark) is tried first,
      then Windows-1252, then Latin-1 (which can read any bytes). The output
      uses the same encoding, so special characters survive.
    * Quoting may be normalised (fields are quoted only when needed); the
      values themselves are unchanged except for replacements.
"""

from __future__ import annotations

import csv
import io
from pathlib import Path
from typing import List, Tuple

from scrubber.handlers import FileResult
from scrubber.scrub import TextScrubber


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
        return csv.Sniffer().sniff(text[:8192], delimiters=",;\t|")
    except csv.Error:
        return csv.excel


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
    headers = rows[0] if rows else []
    result = FileResult()

    for row_index, row in enumerate(rows):
        for col_index, value in enumerate(row):
            # Header row cells get no hint; cells below get their column's header.
            header = headers[col_index] if row_index > 0 and col_index < len(headers) else ""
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
