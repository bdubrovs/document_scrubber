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
from typing import AbstractSet, Callable, Dict, Iterable, List, Optional, Set, Tuple

from scrubber.detectors import (
    ACCOUNT_CANDIDATE,
    LETTERED_CANDIDATE,
    account_chars,
    account_key,
    digits_only,
    find_confirmed_ssns,
    find_formatted_ssns,
    find_spaced_known,
    has_letters,
    normalize_separators,
    reading_form,
)
from scrubber.scrub import Replacement


# A run of letters and digits.
_WORD = re.compile(r"[^\W_]+")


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


def blanker(numbers: Iterable[str]) -> Callable[[str], str]:
    """A function that blanks these numbers out of a text, the same length.

    For the longer numbers the scrubber left on purpose although they hold a
    dictionary account ("44332211-2026"), exactly as written. Each goes only
    where it stands whole: with no letter or digit touching it.
    """
    # Found by their first run of letters and digits, so a long text is read
    # once however many numbers there are: run -> [(characters before it, number)].
    by_start: Dict[str, List[Tuple[int, str]]] = {}
    for number in sorted({normalize_separators(n) for n in numbers}, key=len, reverse=True):
        first = _WORD.search(number)
        if first:
            by_start.setdefault(first.group(0), []).append((first.start(), number))

    def blank(text: str) -> str:
        """text with the numbers blanked out."""
        if not by_start:
            return text
        plain, out, done = normalize_separators(text), [], 0
        for word in _WORD.finditer(plain):
            for before, number in by_start.get(word.group(0), ()):  # the longest first
                start = word.start() - before
                end = start + len(number)
                if start >= done and plain.startswith(number, start) and not plain[end:end + 1].isalnum():
                    out += [text[done:start], "\0" * len(number)]
                    done = end
                    break
        return "".join(out) + text[done:]

    return blank


def leftover_reason(strings: Iterable[str], replacements: List[Replacement],
                    min_digits: int, without: Optional[Iterable[str]] = None,
                    without_ssns: Optional[Iterable[str]] = None,
                    confirmed_ssns: AbstractSet[str] = frozenset()) -> Optional[str]:
    """Return why the strings are unsafe, or None if they are clean.

    Unsafe means one of:
      * a confirmed SSN's digits can still be found in any single string
        (checked string by string, never the joined text, so digits split
        across two strings are not a miss);
      * a replaced value can still be found as a whole number. Only values
        with at least min_digits digits (and every SSN) are checked: a short
        known account number ("12345") is only replaced in account context,
        so the same digits may rightly remain elsewhere (a ZIP code);
      * a replaced account number can still be found written with more or
        fewer leading zeros, or with dashes ("123456" or "0000-123456" after
        "000123456" was replaced), at least min_digits digits long;
      * an SSN-shaped number (123-45-6789) is still present.
    without  the strings with the numbers left on purpose blanked out (see
             blanker), if there are any. Those are listed for the user, so an
             account number inside one is not a miss; anywhere else it still is
    without_ssns  the same for SSNs: only the longer numbers listed because
             they look like they hold one are blanked out
    confirmed_ssns  9-digit strings the user approved; each is checked in
             every string individually (a confirmed SSN is never the joined text)
    The reason never contains the value itself.
    """
    strings = list(strings)
    # Check confirmed SSNs first, string by string.  Digits split across two
    # separate strings are not one number, so we never join them here.
    for s in strings:
        if find_confirmed_ssns(reading_form(s), confirmed_ssns):
            return "an SSN you confirmed is still readable"
    raw = "\n".join(strings)
    raw_ssns = raw if without_ssns is None else "\n".join(without_ssns)
    raw_without = raw if without is None else "\n".join(without)
    checked = {}  # value as written -> its kind ("ssn" / "account")
    for record in replacements:
        if record.kind != "ssn" and len(account_chars(record.original)) < min_digits:
            continue
        checked.setdefault(normalize_separators(record.original), record.kind)
    left = (found_whole(normalize_separators(raw_ssns),
                        [v for v, kind in checked.items() if kind == "ssn"])
            | found_whole(normalize_separators(raw_without),
                          [v for v, kind in checked.items() if kind != "ssn"]))
    if left:
        value, kind = next((v, k) for v, k in checked.items() if v in left)
        reason = f"a replaced {kind} value is still readable"
        if kind == "ssn" and value.isdecimal():
            # Only a label tells such an SSN from any other number.
            reason += f" (the same {len(value)} digits also appear without an SSN label)"
        return reason
    account_keys = {account_key(r.original) for r in replacements if r.kind == "account"}
    # Read as the scrubber reads it, so both agree on where a number ends.
    if found_account_keys(reading_form(raw_without), account_keys, min_digits):
        return "a replaced account value is still readable"
    if find_formatted_ssns(reading_form(raw_ssns)):
        return "an SSN is still readable"
    return None
