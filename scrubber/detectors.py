"""
Finds sensitive numbers in a piece of text.

WHERE IT SITS
    scrub.py calls these functions on every piece of text a file handler
    pulls out of a document (a CSV cell, a Word paragraph, a PDF text block).
    This module only FINDS values; it never decides replacements.

DATA FLOW
    text (+ hints such as "this cell is under an SSN column header")
      -> regular expressions pick candidate numbers
      -> rules (validity, nearby keywords) keep or drop each candidate
      -> a list of Finding(start, end, kind, text), in text order

KEY RULES
    * A number glued to letters, '-' or '_' (ABC123456789, ID-123-45-6789) is
      never matched: it is part of a larger code, not a standalone number.
    * Formatted SSNs (123-45-6789, 123 45 6789) are found anywhere. A plain
      9-digit number is an SSN only when an SSN keyword is just before it, or
      the caller says it sits under an SSN column header.
    * Numbers that can never be SSNs (area 000, 666 or 9xx, group 00, serial
      0000) are ignored, which removes many false positives.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Iterable, List

# How far back (in characters) an SSN keyword may be from the number.
SSN_KEYWORD_WINDOW = 30

# 3 digits, separator, 2 digits, the SAME separator, 4 digits.
# (?<![\w-]) / (?![\w-]) stop matches inside longer codes such as
# "ID-123-45-6789" or "123-45-67890".
SSN_FORMATTED = re.compile(r"(?<![\w-])(\d{3})([- ])(\d{2})\2(\d{4})(?![\w-])")

# Exactly 9 digits standing alone.
NINE_DIGITS = re.compile(r"(?<![\w-])\d{9}(?![\w-])")


@dataclass(frozen=True)
class Finding:
    """One sensitive value found in a text.

    start, end  character positions in the text (Python slice: text[start:end])
    kind        "ssn" or "account"
    text        the original characters, exactly as they appear
    """

    start: int
    end: int
    kind: str
    text: str


def digits_only(text: str) -> str:
    """Return just the digits of text, converted to plain ASCII 0-9.

    Why: documents may contain digits from other scripts (for example
    full-width ０１２). Regex \\d matches them, so they must compare equal
    to their ASCII forms. Only "decimal" digits count; superscripts and
    fractions are dropped.
    """
    return "".join(str(unicodedata.decimal(ch)) for ch in text if ch.isdecimal())


def is_valid_ssn(digits: str) -> bool:
    """True if the 9 digits could be a real SSN under SSA numbering rules.

    Area (first 3) is never 000, 666 or 900-999; group (middle 2) is never
    00; serial (last 4) is never 0000.
    """
    if len(digits) != 9:
        return False
    area, group, serial = digits[:3], digits[3:5], digits[5:]
    if area in ("000", "666") or area[0] == "9":
        return False
    return group != "00" and serial != "0000"


def keyword_before(text: str, position: int, keywords: Iterable[str], window: int) -> bool:
    """True if one of the keywords ends within `window` characters before position.

    The text between the keyword and the number must contain no digits, so
    "SSN 078-05-1120, phone 5551234567" does not tie "SSN" to the phone.
    Matching ignores case, and a keyword must be a whole word ("ssn" is not
    found inside "lessness").
    """
    start = max(0, position - window)
    before = text[start:position].lower()
    for keyword in keywords:
        # Whole-word match: no letter or digit right before or after it.
        pattern = r"(?<![a-z0-9])" + re.escape(keyword) + r"(?![a-z0-9])"
        for match in re.finditer(pattern, before):
            gap = before[match.end():]
            if not any(ch.isdigit() for ch in gap):
                return True
    return False


def find_ssns(text: str, keywords: Iterable[str], column_is_ssn: bool = False) -> List[Finding]:
    """Find every SSN in text.

    keywords       SSN keywords from settings (lower case).
    column_is_ssn  True when the text sits under a column header containing
                   an SSN keyword; then a plain 9-digit number needs no
                   keyword of its own.

    Returns findings in text order. Overlaps are impossible: the two
    patterns can never match the same characters.
    """
    keywords = tuple(keywords)
    findings = []

    # 1. Formatted SSNs are recognised by their shape alone.
    for match in SSN_FORMATTED.finditer(text):
        digits = digits_only(match.group(1) + match.group(3) + match.group(4))
        if is_valid_ssn(digits):
            findings.append(Finding(match.start(), match.end(), "ssn", match.group(0)))

    # 2. Plain 9-digit numbers need a keyword or a column header.
    for match in NINE_DIGITS.finditer(text):
        if not is_valid_ssn(digits_only(match.group(0))):
            continue
        if column_is_ssn or keyword_before(text, match.start(), keywords, SSN_KEYWORD_WINDOW):
            findings.append(Finding(match.start(), match.end(), "ssn", match.group(0)))

    findings.sort(key=lambda f: f.start)
    return findings
