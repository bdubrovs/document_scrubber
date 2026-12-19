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
    * An account number already in the dictionary is found anywhere. A NEW
      account number (6-17 digits by default) is found only when an account
      keyword is just before it with no exclude word (phone, date, ...) in
      between, when it follows another account number in a list
      ("Accounts: 12345678, 23456789"), or when the caller says it sits under
      an account column header.
    * Money and decimals ($12345678, 1234567.89, 1,234,567) and slash dates
      (01/15/2024) are never account candidates. Dates written with dashes
      (2024-01-15, 01-15-2024) are never NEW account numbers, even after an
      account keyword ("Account opened 2024-01-15") or in an account column
      ("Account Open Date"); only a dictionary entry can match one.
    * find_review_numbers() lists the long numbers left over, so a person can
      check whether any is an account number nobody labelled. Phone numbers,
      dates and numbers after an exclude word are left off that list.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Callable, Iterable, List

# How far back (in characters) an SSN keyword may be from the number.
SSN_KEYWORD_WINDOW = 30

# Most words allowed between a keyword and its number ("number on file").
MAX_GAP_WORDS = 3

# A word (letters only) and a sentence break (". " followed by a capital).
_WORD = re.compile(r"[^\W\d_]+")
_SENTENCE_BREAK = re.compile(r"[.!?]\s+[A-Z]")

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
    known       True for an account number already in the dictionary
    """

    start: int
    end: int
    kind: str
    text: str
    known: bool = False


# Look-alike dashes and spaces, mapped to "-" and " " before detection.
# Word and PDFs often use a non-breaking hyphen (U+2011) or a non-breaking
# space (U+00A0) inside numbers. Each maps to ONE character, so positions in
# the normalised text are the same as in the original.
_LOOKALIKES = str.maketrans({
    **{chr(c): "-" for c in range(0x2010, 0x2016)},  # hyphens and dashes
    "\u2212": "-",                                   # minus sign
    "\u00a0": " ", "\u2007": " ", "\u202f": " ",     # non-breaking spaces
})


def normalize_separators(text: str) -> str:
    """Replace look-alike dashes and spaces with "-" and " " (same length)."""
    return text.translate(_LOOKALIKES)


def digits_only(text: str) -> str:
    """Return just the digits of text, converted to plain ASCII 0-9.

    Why: documents may contain digits from other scripts (for example
    full-width ０１２). Regex \\d matches them, so they must compare equal
    to their ASCII forms. Only "decimal" digits count; superscripts and
    fractions are dropped.
    """
    return "".join(str(unicodedata.decimal(ch)) for ch in text if ch.isdecimal())


def account_key(text: str) -> str:
    """The form two account numbers are compared in: digits, no leading zeros.

    "000123", "123", "0-0123" and full-width "１２３" all give "123", because
    leading zeros come and go between formats (Excel drops them, statements
    pad them). Every comparison of account numbers goes through this.
    All zeros gives "0".
    """
    return digits_only(text).lstrip("0") or "0"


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


def _word_pattern(keyword: str) -> str:
    """Regex for keyword as a whole word: no letter or digit touching it.

    A plural "s" is allowed, so "accounts" matches the keyword "account".
    """
    return r"(?<![a-z0-9])" + re.escape(keyword) + r"s?(?![a-z0-9])"


def contains_keyword(text: str, keywords: Iterable[str]) -> bool:
    """True if any keyword appears in text as a whole word (case ignored).

    Used for column headers: "Account Number" contains "account".
    """
    lowered = text.lower()
    return any(re.search(_word_pattern(k), lowered) for k in keywords)


def keyword_before(text: str, position: int, keywords: Iterable[str], window: int,
                   exclude: Iterable[str] = ()) -> bool:
    """True if one of the keywords ends within `window` characters before position.

    The text between the keyword and the number (the "gap") must:
      * contain no digits, so "SSN 078-05-1120, phone 5551234567" does not
        tie "SSN" to the phone number;
      * contain none of the exclude words, so "Account holder phone:
        5551234567" is not an account number;
      * hold at most MAX_GAP_WORDS words ("Account number on file:" is fine);
      * not cross a sentence break (". " then a capital letter), so in
        "SSN: XXX-XX-XXXX. Order 503770455" the order number is not an SSN.
        This also keeps a second run over scrubbed output from changing it.
    Matching ignores case, and a keyword must be a whole word ("ssn" is not
    found inside "classnames").
    """
    start = max(0, position - window)
    original = text[start:position]
    before = original.lower()
    exclude = tuple(exclude)
    for keyword in keywords:
        for match in re.finditer(_word_pattern(keyword), before):
            gap = before[match.end():]
            if any(ch.isdigit() for ch in gap):
                continue
            if exclude and contains_keyword(gap, exclude):
                continue
            if len(_WORD.findall(gap)) > MAX_GAP_WORDS:
                continue
            if _SENTENCE_BREAK.search(original[match.end():]):
                continue
            return True
    return False


def find_formatted_ssns(text: str) -> List[Finding]:
    """Find SSNs written with separators (123-45-6789 or 123 45 6789).

    These are recognised by their shape alone; no keyword is needed.
    """
    findings = []
    for match in SSN_FORMATTED.finditer(text):
        digits = digits_only(match.group(1) + match.group(3) + match.group(4))
        if is_valid_ssn(digits):
            findings.append(Finding(match.start(), match.end(), "ssn", match.group(0)))
    return findings


def find_bare_ssns(text: str, keywords: Iterable[str], column_is_ssn: bool = False) -> List[Finding]:
    """Find plain 9-digit SSNs (123456789).

    A plain 9-digit number is only an SSN when an SSN keyword is just before
    it, or column_is_ssn is True (the text sits under an SSN column header).
    """
    keywords = tuple(keywords)
    findings = []
    for match in NINE_DIGITS.finditer(text):
        if not is_valid_ssn(digits_only(match.group(0))):
            continue
        if column_is_ssn or keyword_before(text, match.start(), keywords, SSN_KEYWORD_WINDOW):
            findings.append(Finding(match.start(), match.end(), "ssn", match.group(0)))
    return findings


def find_ssns(text: str, keywords: Iterable[str], column_is_ssn: bool = False) -> List[Finding]:
    """Find every SSN in text: formatted ones plus keyword-marked plain ones.

    keywords       SSN keywords from settings (lower case).
    column_is_ssn  True when the text sits under a column header containing
                   an SSN keyword.

    Returns findings in text order. The two patterns can never match the same
    characters, so there are no overlaps.
    """
    findings = find_formatted_ssns(text) + find_bare_ssns(text, keywords, column_is_ssn)
    findings.sort(key=lambda f: f.start)
    return findings


# ---------------------------------------------------------------------------
# Account numbers
# ---------------------------------------------------------------------------

# How far back (in characters) an account keyword may be from the number.
ACCOUNT_KEYWORD_WINDOW = 40

# A candidate account number. Two shapes:
#   * groups of 4 digits separated by single spaces (1234 5678 9012), the
#     only case where spaces may sit inside a number, so "account 12345678
#     2024" is not read as one 12-digit number;
#   * digits, optionally joined by single dashes (12345678, 0000-12345).
# Before it: no letter/digit/_, '-', '/' or currency sign; not a thousands
# group ("1,234,567"); not the decimals of a number ("1.5"). A '.' after a
# word is fine ("No.12345678"). After it: no letter/digit/_, '-', '/', and no
# decimal or thousands part (".89", ",567").
ACCOUNT_CANDIDATE = re.compile(
    r"(?<![\w\-/$€£¥])(?<!\d,)(?<!\d\.)"
    r"(?:\d{4}(?: \d{4})+(?: \d{1,4})?|\d+(?:-\d+)*)"
    r"(?![\w\-/]|[.,]\d)"
)

# A date written with dashes: 2024-01-15 (year first), or 01-15-2024 /
# 15-01-2024 (year last; one of the first two parts is a month). Such a
# value is never taken as a NEW account number: otherwise "Account opened
# 2024-01-15" would put the date into the dictionary, after which it would
# be replaced in every file. Account numbers written in exactly this layout
# are very unlikely; one that is can still be added to the dictionary.
_MONTH = r"(?:0[1-9]|1[0-2])"
_DAY = r"(?:0[1-9]|[12]\d|3[01])"
_YEAR = r"(?:19|20)\d{2}"
DASHED_DATE = re.compile(
    rf"{_YEAR}-{_MONTH}-{_DAY}|(?:{_MONTH}-{_DAY}|{_DAY}-{_MONTH})-{_YEAR}")

# What may sit between two account numbers in a list: a separator word or
# punctuation, nothing else ("12345678, 23456789", "12345678 and 23456789").
LIST_CONNECTOR = re.compile(r"\s*(?:,|;|&|\band\b|\bor\b)?\s*", re.IGNORECASE)


def _overlaps(start: int, end: int, spans: Iterable[Finding]) -> bool:
    """True if [start, end) overlaps any finding's span."""
    return any(start < f.end and f.start < end for f in spans)


def find_accounts(text: str, *, keywords: Iterable[str], exclude: Iterable[str],
                  min_digits: int, max_digits: int,
                  is_known: Callable[[str], bool],
                  column_is_account: bool = False,
                  skip: Iterable[Finding] = ()) -> List[Finding]:
    """Find account numbers in text.

    keywords / exclude     account keywords and exclude words from settings
    min_digits/max_digits  length range for NEW account numbers
    is_known               is_known(digits) -> True if the dictionary has it
    column_is_account      the text sits under an account column header
    skip                   spans already taken (SSNs); never matched again

    A candidate is accepted when (checked in this order):
      1. the dictionary knows it AND it is written with at least min_digits
         digits: accepted anywhere, with no keyword needed;
      2. otherwise, if it is a dashed date (DASHED_DATE), it is rejected
         (with context, it still continues a list of accounts);
      3. otherwise it needs context, one of: the column is an account column;
         it follows an accepted account number with only a list connector in
         between; an account keyword is just before it (with no exclude word
         in between). A known number written short ("12345") is accepted
         this way, any length; an unknown one must be min..max digits long.
    Why rule 2 exists: see DASHED_DATE.
    Why rule 1 has a length limit: the dictionary ignores leading zeros, so
    the entry 000012345 matches "12345". Without the limit every ZIP code or
    quantity equal to a short dictionary number would be replaced.
    """
    keywords, exclude, skip = tuple(keywords), tuple(exclude), tuple(skip)
    findings = []
    chain_end = None  # end of the last accepted number, for lists

    for match in ACCOUNT_CANDIDATE.finditer(text):
        start, end, raw = match.start(), match.end(), match.group(0)
        if _overlaps(start, end, skip):
            chain_end = None  # an SSN breaks a list of accounts
            continue
        digits = digits_only(raw)
        known = is_known(digits)

        # Rule 1: a known number, written long enough, needs no context.
        if known and len(digits) >= min_digits:
            findings.append(Finding(start, end, "account", raw, known=True))
            chain_end = end
            continue

        # Rule 2: a dashed date is never a new account number. If it has
        # account context it is skipped but keeps a list going, so in
        # "Accounts: 2026-01-15, 87654321" the second number is still found.
        in_list = chain_end is not None and LIST_CONNECTOR.fullmatch(text[chain_end:start])
        has_context = bool(column_is_account or in_list or keyword_before(
            text, start, keywords, ACCOUNT_KEYWORD_WINDOW, exclude))
        if DASHED_DATE.fullmatch(raw):
            chain_end = end if has_context else None
            continue

        # Rule 3: everything else needs context and (if new) the right length.
        if (not known and not min_digits <= len(digits) <= max_digits) or not has_context:
            chain_end = None
            continue
        findings.append(Finding(start, end, "account", raw, known=known))
        chain_end = end

    return findings


# ---------------------------------------------------------------------------
# Numbers to review
# ---------------------------------------------------------------------------

# US phone layouts: 555-123-4567, 555.123.4567, (555) 123-4567,
# +1 555 123 4567. Never listed for review. Trade-off: an account number
# written in the same 3-3-4 layout is not listed either; giving it a label
# ("Account 555-123-4567") gets it scrubbed, since labelled numbers are
# always found whatever their layout.
PHONE_SHAPE = re.compile(
    r"(?<![\w\-])(?:\+?1[ .\-]?)?(?:\(\d{3}\) ?|\d{3}[ .\-])\d{3}[ .\-]\d{4}(?![\w\-])")

# ISO dates such as 2024-01-15, and dashed dates with the year last
# (01-15-2024). Never listed for review.
ISO_DATE = re.compile(r"(?<![\w\-])(?:\d{4}-\d{2}-\d{2}|" + DASHED_DATE.pattern + r")(?![\w\-])")


def find_review_numbers(text: str, *, taken: Iterable[Finding], exclude: Iterable[str],
                        min_digits: int) -> List[Finding]:
    """Long numbers that were NOT replaced, for a person to check.

    text        the (normalised) text that was scrubbed
    taken       the findings that are being replaced (never listed)
    exclude     exclude words from settings (phone, date, ...): a number
                right after one is not listed
    min_digits  shortest number listed (the same minimum as new accounts)

    Uses the account-number shape, so money, decimals and slash dates are
    never listed; phone numbers and ISO dates are skipped too. Returns
    findings of kind "review".
    """
    taken = tuple(taken)
    exclude = tuple(exclude)
    not_numbers = [Finding(m.start(), m.end(), "other", m.group(0))
                   for pattern in (PHONE_SHAPE, ISO_DATE) for m in pattern.finditer(text)]
    found = []
    for match in ACCOUNT_CANDIDATE.finditer(text):
        start, end = match.start(), match.end()
        if len(digits_only(match.group(0))) < min_digits:
            continue
        if _overlaps(start, end, taken) or _overlaps(start, end, not_numbers):
            continue
        if exclude and keyword_before(text, start, exclude, ACCOUNT_KEYWORD_WINDOW):
            continue
        found.append(Finding(start, end, "review", match.group(0)))
    return found
