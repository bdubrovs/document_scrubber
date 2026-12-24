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

from scrubber.detectors import (
    ACCOUNT_CANDIDATE,
    LETTERED_CANDIDATE,
    account_chars,
    account_key,
    digits_only,
    find_formatted_ssns,
    find_spaced_known,
    has_letters,
    normalize_separators,
)
from scrubber.scrub import Replacement


def found_whole(text: str, values: Iterable[str]) -> Set[str]:
    """The values that appear in text as a whole number.

    "Whole" means no digit right before or right after it, so "12345678"
    is not found inside "912345678". This gives exactly the same answer as
    searching for each value on its own, but in a few passes
    over the text instead of one pass per value: a big spreadsheet has
    thousands of replaced values and a long text, and one search each
    took minutes.

    A value with letters (AB1234567) must also have no letter touching it:
    CAB1234567 and AB1234567X are other codes, not the same account.

    How: values are grouped by shape (their separators, with each run of
    digits standing for "any digits"; 123-45-6789 has the shape
    DIGITS-DIGITS-DIGITS). One search per shape lists every place the text
    holds that shape, then those are checked against the values. The
    search is a lookahead, so overlapping places are all listed ("34-56"
    inside "12-34-56" too), and each run of digits is read whole, since a
    run can only end where the shape's next character is not a digit.
    """
    values = set(values)
    # Each shape with the characters that may not touch it: digits, or
    # letters and digits when the value has letters.
    shapes = {(re.sub(r"\d+", lambda _: r"\d+", re.escape(value)),
               r"[^\W_]" if has_letters(value) else r"\d") for value in values}
    present = set()
    for shape, edge in shapes:
        present.update(re.findall(rf"(?<!{edge})(?=({shape})(?!{edge}))", text))
    return values & present


# The ways a number can be written whole in the output, for comparing
# account numbers whatever their leading zeros: a plain run of digits
# (glued to letters or not, like found_whole), digits joined by single
# dashes (0000-12345), and anything the account detector reads as one
# number (1234 5678 9012).
_DIGIT_RUN = re.compile(r"(?<!\d)\d+(?!\d)")
_DASHED_RUN = re.compile(r"(?<![\d-])\d+(?:-\d+)+(?![\d-])")


def found_account_keys(text: str, keys: Set[str], min_digits: int) -> Set[str]:
    """The account keys (see detectors.account_key) still written in text.

    Leading zeros vary between formats, so after "000123456" is replaced,
    "123456" or "0000-123456" left in the output is the same account
    still readable. Only forms with at least min_digits digits count: the
    scrubber replaces a known number written that long anywhere, while a
    shorter one ("12345") may rightly remain (a ZIP code).

    Numbers with letters are found as LETTERED_CANDIDATE reads them
    ("ab-1234567" after "AB1234567" was replaced), case ignored, and also
    written with spaces ("AB 1234567"), as find_spaced_known reads them.
    """
    present = set()
    for pattern in (_DIGIT_RUN, _DASHED_RUN, ACCOUNT_CANDIDATE):
        for match in pattern.finditer(text):
            digits = digits_only(match.group(0))
            if len(digits) >= min_digits and account_key(digits) in keys:
                present.add(account_key(digits))
    for match in LETTERED_CANDIDATE.finditer(text):
        chars = account_chars(match.group(0))
        if len(chars) >= min_digits and account_key(chars) in keys:
            present.add(account_key(chars))
    if any(has_letters(key) for key in keys):  # the slower search, only if needed
        present.update(account_key(f.text) for f in find_spaced_known(
            text, lambda chars: account_key(chars) in keys, min_digits))
    return present


def _without(text: str, numbers: Iterable[str]) -> str:
    """text with each of these numbers blanked out where it stands whole."""
    numbers = sorted({normalize_separators(n) for n in numbers}, key=len, reverse=True)
    if not numbers:
        return text
    pattern = "|".join(re.escape(n) for n in numbers)  # the longest is tried first
    return re.sub(rf"(?<![^\W_])(?:{pattern})(?![^\W_])", "\0", text)


def leftover_reason(strings: Iterable[str], replacements: List[Replacement],
                    min_digits: int, left_inside: Iterable[str] = ()) -> Optional[str]:
    """Return why the strings are unsafe, or None if they are clean.

    Unsafe means one of:
      * a replaced value can still be found as a whole number. Only values
        with at least min_digits digits (and every SSN) are checked: a short
        known account number ("12345") is only replaced in account context,
        so the same digits may rightly remain elsewhere (a ZIP code);
      * a replaced account number can still be found written with more or
        fewer leading zeros, or with dashes ("123456" or "0000-123456" after
        "000123456" was replaced), at least min_digits digits long;
      * an SSN-shaped number (123-45-6789) is still present.
    left_inside  longer numbers the scrubber left on purpose although they
                 hold a dictionary account ("44332211-2026"), exactly as
                 written. They are listed for the user, so an account number
                 inside one is not a miss; anywhere else it still is. They
                 make no difference to the search for SSNs.
    The reason never contains the value itself.
    """
    text = normalize_separators("\n".join(strings))
    checked = {}  # value as written -> its kind ("ssn" / "account")
    for record in replacements:
        if record.kind != "ssn" and len(account_chars(record.original)) < min_digits:
            continue
        checked.setdefault(normalize_separators(record.original), record.kind)
    without = _without(text, left_inside)
    left = (found_whole(text, [v for v, kind in checked.items() if kind == "ssn"])
            | found_whole(without, [v for v, kind in checked.items() if kind != "ssn"]))
    if left:
        value, kind = next((v, k) for v, k in checked.items() if v in left)
        reason = f"a replaced {kind} value is still readable"
        if kind == "ssn" and value.isdecimal():
            # Only a label tells such an SSN from any other 9 digits.
            reason += " (the same 9 digits also appear without an SSN label)"
        return reason
    account_keys = {account_key(r.original) for r in replacements if r.kind == "account"}
    if found_account_keys(without, account_keys, min_digits):
        return "a replaced account value is still readable"
    if find_formatted_ssns(text):
        return "an SSN is still readable"
    return None
