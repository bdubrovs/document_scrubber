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
from typing import Iterable, List, Optional

from scrubber.detectors import digits_only, find_formatted_ssns, normalize_separators
from scrubber.scrub import Replacement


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
    for record in replacements:
        if record.kind != "ssn" and len(digits_only(record.original)) < min_digits:
            continue
        original = normalize_separators(record.original)
        if re.search(r"(?<!\d)" + re.escape(original) + r"(?!\d)", text):
            return f"a replaced {record.kind} value is still readable"
    if find_formatted_ssns(text):
        return "an SSN is still readable"
    return None
