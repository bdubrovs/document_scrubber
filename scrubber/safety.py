"""
The post-save safety check shared by every handler.

WHERE IT SITS
    After a handler saves its output, it re-reads every piece of text it can
    from the saved file and calls leftover_reason(). Office files do this in
    handlers/office_zip.verify_output(); PDFs in pdf_handler._verify().
    If a reason comes back, the handler deletes the output and raises, so an
    unsafe file never reaches the output folder.
"""

from __future__ import annotations

import re
from typing import Iterable, List, Optional, Set

from scrubber.detectors import digits_only, find_formatted_ssns, normalize_separators
from scrubber.scrub import Replacement


def found_whole(text: str, values: Iterable[str]) -> Set[str]:
    """The values that appear in text as a whole number.

    "Whole" means no digit right before or right after it, so "12345678"
    is not found inside "912345678". This gives exactly the same answer as
    searching for each value with (?<!\\d)VALUE(?!\\d), but in a few passes
    over the text instead of one pass per value: a big spreadsheet has
    thousands of replaced values and a long text, and one search each
    took minutes.

    How: values are grouped by shape (their separators, with each run of
    digits standing for "any digits"; 123-45-6789 has the shape
    DIGITS-DIGITS-DIGITS). One search per shape lists every place the text
    holds that shape, then those are checked against the values. The
    search is a lookahead, so overlapping places are all listed ("34-56"
    inside "12-34-56" too), and each run of digits is read whole, since a
    run can only end where the shape's next character is not a digit.
    """
    values = set(values)
    shapes = {re.sub(r"\d+", lambda _: r"\d+", re.escape(value)) for value in values}
    present = set()
    for shape in shapes:
        present.update(re.findall(rf"(?<!\d)(?=({shape})(?!\d))", text))
    return values & present


def leftover_reason(strings: Iterable[str], replacements: List[Replacement],
                    min_digits: int) -> Optional[str]:
    """Return why the strings are unsafe, or None if they are clean.

    Unsafe means one of:
      * a replaced value can still be found as a whole number. Only values
        with at least min_digits digits (and every SSN) are checked: a short
        known account number ("12345") is only replaced in account context,
        so the same digits may rightly remain elsewhere (a ZIP code);
      * an SSN-shaped number (123-45-6789) is still present.
    The reason never contains the value itself.
    """
    text = normalize_separators("\n".join(strings))
    checked = {}  # value as written -> its kind ("ssn" / "account")
    for record in replacements:
        if record.kind != "ssn" and len(digits_only(record.original)) < min_digits:
            continue
        checked.setdefault(normalize_separators(record.original), record.kind)
    left = found_whole(text, checked)
    if left:
        kind = next(kind for value, kind in checked.items() if value in left)
        return f"a replaced {kind} value is still readable"
    if find_formatted_ssns(text):
        return "an SSN is still readable"
    return None
