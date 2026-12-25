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
    * A number glued to letters or '-' (ABC123456789, ID-123-45-6789) is
      never matched: it is part of a larger code, not a standalone number.
      A dictionary account or an SSN's shape in such a code is listed
      (find_inside, find_ssn_inside).
    * A dash belongs to a number only when it joins two parts of it. In
      "123-45-6789- x", ": -44332211" and "44332211—closed" it is punctuation,
      so callers pass text through reading_form() first.
    * An underscore ends a number like a space does, as in file names: in
      "ref_44332211" the number stands by itself. It never joins groups of
      digits into a NEW number and never continues a list; only a dictionary
      account is read across it ("AB_7654321", "4433_2211").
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
    * A blank space (or newline) alone continues a list only when the previous
      number itself had account context (a keyword, column, or its own list
      entry). A real separator (comma, semicolon, '&', 'and', 'or') always
      continues a list. Otherwise a known account would pull in whatever
      number is printed beside it, such as an order number.
    * Money and decimals ($12345678, 1234567.89, 1,234,567) and slash dates
      (01/15/2024) are never account candidates; when the digits are those of a
      dictionary account they are listed (find_inside), not replaced. Dates written with dashes
      (2024-01-15, 01-15-2024) are never NEW account numbers, even after an
      account keyword ("Account opened 2024-01-15") or in an account column
      ("Account Open Date"); only a dictionary entry can match one.
    * Account numbers with letters (AB1234567) follow find_lettered_accounts'
      stricter rules: a dictionary entry is found anywhere, a new one needs
      at least 4 digits and a column headed "Account Number", an account
      keyword or a list, as the with_letters setting allows.
    * Finding a new account number doesn't replace it: scrub.py replaces only
      SSNs and dictionary entries, and lists the rest as suspected.
    * On a PDF page a heading is found by position, so it is judged more
      strictly than a spreadsheet's header: names_number_column() accepts
      only one that names the number itself, never "Account Summary".
    * A dictionary account that is only part of a longer number is never
      silent. In "Account 4433 2211 2026" it is found by itself; without a
      label, joined by dashes, glued to letters or written as an amount, the
      whole may be something else, so find_inside() returns it, to be listed.
    * Under an SSN heading nothing is left without a word: 7 or 8 digits that
      lost their zeros are SSNs if the heading names nothing else
      (names_ssn_column), the rest is listed (find_ssn_column_rest).
    * find_labelled_rest() is the safety net: a labelled number that nothing
      else took is listed, whatever its layout, unless it is a date, a phone or
      an amount. A new layout belongs there, not in another special case.
    * find_review_numbers() lists the long numbers left over, so a person can
      check whether any is an account number nobody labelled. Phone numbers,
      dates and numbers after an exclude word are left off that list.
    * find_beside_lettered() runs last, once everything else is known: a value
      with letters right after a number that was found or listed is listed
      too, since nobody would hear of it otherwise.
    * A PDF page can hold thousands of numbers, so the two functions above
      never compare each one with all the others (see SpanLookup).
    * find_confirmed_ssns() finds the digits of an SSN a person approved,
      in every layout: dashed, spaced, dotted, digit-by-digit, with leading
      zeros lost. ssn_to_confirm() infers which 9-digit value a sighting
      represents, so the page can offer the right confirm choice.
"""

from __future__ import annotations

import bisect
import re
import unicodedata
from dataclasses import dataclass, replace
from typing import AbstractSet, Callable, Iterable, List, Optional, Pattern, Sequence, Tuple

# How far back (in characters) an SSN keyword may be from the number.
SSN_KEYWORD_WINDOW = 30

# Most words allowed between a keyword and its number ("number on file").
MAX_GAP_WORDS = 3

# A word (letters only) and a sentence break (". " followed by a capital).
_WORD = re.compile(r"[^\W\d_]+")
_SENTENCE_BREAK = re.compile(r"[.!?]\s+[A-Z]")

# 3 digits, separator, 2 digits, the SAME separator, 4 digits.
# (?<![^\W_]|-) / (?![^\W_]|-): no letter, digit or "-" may touch it (a "_"
# may), which stops matches inside longer codes such as
# "ID-123-45-6789" or "123-45-67890".
SSN_FORMATTED = re.compile(r"(?<![^\W_]|-)(\d{3})([- ])(\d{2})\2(\d{4})(?![^\W_]|-)")

# Exactly 9 digits standing alone.
NINE_DIGITS = re.compile(r"(?<![^\W_]|-)\d{9}(?![^\W_]|-)")

# A cell with an SSN that lost one or two leading zeros (078051120 -> 78051120).
_LOST_ZEROS = re.compile(r"\s*(\d{7,8})\s*")
# What may follow "SSN" in a header that names the number itself: "SSN", "SSN #".
_ONLY_NUMBER_WORD = re.compile(r"[^a-z0-9#]*(?:#|(?:numbers?|nos?|num|nbr)(?![a-z0-9]))?[^a-z0-9]*")
# Words before "SSN" that name another field or a check of the SSN.
_OTHER_FIELDS = (
    "and", "or", "id", "ein", "tin", "itin", "dob", "birth", "name", "address", "email", "status",
    "code", "type", "verified", "valid", "check", "order", "ref", "reference", "case", "claim",
    "policy", "ticket", "time", "count", "total", "balance", "last", "no", "not", "without")


@dataclass(frozen=True)
class Finding:
    """One sensitive value found in a text.

    start, end  character positions in the text (Python slice: text[start:end])
    kind        "ssn", "account", or "review" for a value that is only listed
    text        the original characters, exactly as they appear
    known       True for an account number already in the dictionary
    reason      why this value was found; "" for known accounts (always
                replaced without needing context). Non-empty only for new
                accounts and review findings:
                  contains     a dictionary account inside a longer number
                  column       under an account column header
                  label        after an account keyword
                  list         following another account in a list
                  after_letters  as one of the three above, but a few letters
                               before it may be part of it
                  unclear      labelled, but what stands around it or between its
                               groups leaves open where it starts or ends (review)
                  look_alike   phone/ZIP shape in an account column (review)
                  ssn_inside   an SSN's shape inside a longer number (review)
                  ssn_label    labelled as an SSN, but not written like one (review)
                  nine_digits  9 digits with no label (possible SSN, review)
                  beside       right after a number that was found or listed
                               (review)
                  unlabelled   long number, no context (review)
                  unlabelled_letters  the same, but a few letters before it may
                               be part of it (review)
    """

    start: int
    end: int
    kind: str
    text: str
    known: bool = False
    reason: str = ""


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


# Stands for a dash that is punctuation, not part of a number. Nothing else in
# this module looks for it, except where a dictionary entry may hold one.
_LOOSE_DASH = "\u2e3a"
# A long dash (en, em, horizontal bar) beside a letter: "6789—on file".
_LONG_DASH_BY_WORD = re.compile("(?<=[^\\W\\d_])[\u2013-\u2015]|[\u2013-\u2015](?=[^\\W\\d_])")
# A dash with no letter or digit on one of its sides: "6789- x", ": -123". A "*"
# counts as one: it is a digit masked earlier ("****-**345").
_DASH_AT_EDGE = re.compile(r"(?<![^\W_]|\*)-|-(?![^\W_]|\*)")


def reading_form(text: str) -> str:
    """The text as the detectors read it: the same length, so positions fit.

    As normalize_separators, but a dash that doesn't join two parts of a number
    becomes _LOOSE_DASH, so a number beside it stands by itself: a dash at the
    edge of a word, and a long dash between a number and a word. A long dash
    between two digits still joins them: Word may write 123–45–6789 so.
    """
    return _DASH_AT_EDGE.sub(
        _LOOSE_DASH, normalize_separators(_LONG_DASH_BY_WORD.sub(_LOOSE_DASH, text)))


def digits_only(text: str) -> str:
    """Return just the digits of text, converted to plain ASCII 0-9.

    Why: documents may contain digits from other scripts (for example
    full-width ０１２). Regex \\d matches them, so they must compare equal
    to their ASCII forms. Only "decimal" digits count; superscripts and
    fractions are dropped.
    """
    return "".join(str(unicodedata.decimal(ch)) for ch in text if ch.isdecimal())


def has_letters(text: str) -> bool:
    """True if text holds at least one letter (any script)."""
    return any(ch.isalpha() for ch in text)


def account_chars(text: str) -> str:
    """The letters and digits of an account number, separators dropped.

    Digits become plain ASCII 0-9 (as in digits_only); letters are kept as
    written. "AB-1234 567" -> "AB1234567". For a number with no letters
    this is the same as digits_only.
    """
    out = []
    for ch in text:
        if ch.isdecimal():
            out.append(str(unicodedata.decimal(ch)))
        elif ch.isalpha():
            out.append(unicodedata.normalize("NFKC", ch))
    return "".join(out)


def account_key(text: str) -> str:
    """The form two account numbers are compared in.

    Digits only: no leading zeros. "000123", "123", "0-0123" and full-width
    "１２３" all give "123", because leading zeros come and go between
    formats (Excel drops them, statements pad them). All zeros gives "0".

    With letters: the letters and digits, upper case, separators dropped,
    zeros kept. "ab-0123", "AB 0123" and "AB0123" all give "AB0123"; it is
    never equal to a digits-only key, so "AB123456" and "123456" are two
    different accounts.

    Every comparison of account numbers goes through this.
    """
    if has_letters(text):
        return account_chars(text).upper()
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


def names_ssn_column(header: str, keywords: Iterable[str], other_words: Iterable[str]) -> bool:
    """True if a header says its column holds SSNs and nothing else.

    keywords     SSN keywords from settings
    other_words  the account and exclude words from settings

    Only there may 7 or 8 digits be replaced as an SSN that lost its zeros:
    under "SSN / Phone", "Account or SSN" or "SSN Verified Date" they are more
    likely something else. So nothing but a word for number may follow the
    keyword, and what stands before it must be plain words ("Employee SSN"),
    none of them naming another field.
    """
    lowered = header.lower()
    for keyword in keywords:
        for match in re.finditer(_word_pattern(keyword), lowered):
            before = lowered[:match.start()]
            if (_ONLY_NUMBER_WORD.fullmatch(lowered, match.end())
                    and not re.search(r"[^\w\s.'-]|[\d_]", before)
                    and not contains_keyword(before, (*other_words, *_OTHER_FIELDS))):
                return True
    return False


def find_bare_ssns(text: str, keywords: Iterable[str], column_is_ssn: bool = False,
                   zeros_lost: bool = False) -> List[Finding]:
    """Find plain 9-digit SSNs (123456789).

    A plain 9-digit number is only an SSN when an SSN keyword is just before
    it, or column_is_ssn is True (the text sits under an SSN column header).
    With zeros_lost (see names_ssn_column), 7 or 8 digits that are all of the
    text count too, if they are an SSN with its leading zeros back:
    spreadsheets drop those.
    """
    keywords = tuple(keywords)
    findings = []
    short = _LOST_ZEROS.fullmatch(text) if zeros_lost else None
    if short and is_valid_ssn(digits_only(short.group(1)).zfill(9)):
        return [Finding(short.start(1), short.end(1), "ssn", short.group(1))]
    for match in NINE_DIGITS.finditer(text):
        if not is_valid_ssn(digits_only(match.group(0))):
            continue
        if column_is_ssn or keyword_before(text, match.start(), keywords, SSN_KEYWORD_WINDOW):
            findings.append(Finding(match.start(), match.end(), "ssn", match.group(0)))
    return findings


# Characters allowed between digit groups when matching a confirmed SSN.
# Up to 5 non-word non-newline characters or underscores: covers dashes,
# spaces, dots and similar separators but never letters, digits or line breaks.
_SSN_GAP = re.compile(r"(?:[^\w\n\r\v\f\0]|_){0,5}")

# Every maximal run of decimal digits in a text.
_DIGIT_GROUP = re.compile(r"\d+")


def find_confirmed_ssns(text: str, confirmed: AbstractSet[str]) -> List[Finding]:
    """Find the digits of a confirmed SSN wherever they are written in text.

    confirmed  9-digit ASCII digit strings the user approved; each is
               matched against every group-of-digits sequence in text.

    Two digit groups are joined when the characters between them fully match
    _SSN_GAP (up to 5 non-word non-newline non-digit chars or underscores).
    Among all extensions of a given start, the longest one whose digits
    zero-padded to 9 are in confirmed is kept, provided it has at least
    _SHORTEST_SSN digits.

    No digit touches a match from outside, because _DIGIT_GROUP matches
    maximal runs. Letters and dashes may touch it ("ID-234-56-7890"), but
    letters and line breaks never join two groups.
    Returns findings in text order with no overlaps.
    """
    if not confirmed:
        return []

    groups = list(_DIGIT_GROUP.finditer(text))
    n = len(groups)
    findings = []
    skip_before = 0  # skip groups already covered by a previous match

    for i in range(n):
        if groups[i].start() < skip_before:
            continue
        total = digits_only(groups[i].group())
        if len(total) > 9:
            continue  # single group already exceeds 9 digits
        j = i
        best = None  # (start, end) of the longest matching extension

        while True:
            if len(total) >= _SHORTEST_SSN:
                padded = total.zfill(9)
                if padded in confirmed:
                    # Update best; later j means more groups = longer match.
                    best = (groups[i].start(), groups[j].end())
            # Try extending to the next group.
            if j + 1 >= n:
                break
            gap_text = text[groups[j].end():groups[j + 1].start()]
            if not _SSN_GAP.fullmatch(gap_text):
                break
            next_d = digits_only(groups[j + 1].group())
            if len(total) + len(next_d) > 9:
                break
            total += next_d
            j += 1

        if best is not None:
            start, end = best
            findings.append(Finding(start, end, "ssn", text[start:end]))
            skip_before = end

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
# Before it: no letter/digit, '-', '/' or currency sign; not a thousands
# group ("1,234,567"); not the decimals of a number ("1.5"). A '.' after a
# word is fine ("No.12345678"). After it: no letter/digit, '-', '/', and no
# decimal or thousands part (".89", ",567").
ACCOUNT_CANDIDATE = re.compile(
    r"(?<![^\W_]|[\-/$€£¥])(?<!\d,)(?<!\d\.)"
    r"(?:\d{4}(?: \d{4})+(?: \d{1,4})?|\d+(?:-\d+)*)"
    r"(?![^\W_]|[\-/]|[.,]\d)"
)

# A date written with dashes: 2024-01-15 (year first), or 01-15-2024 /
# 15-01-2024 (year last; one of the first two parts is a month). Such a
# value is never taken as a NEW account number: otherwise "Account opened
# 2024-01-15" would list the date as a likely account, and an owner who
# approved it would have it replaced in every file. Account numbers written in
# exactly this layout are very unlikely; one that is can still be added to the
# dictionary.
_MONTH = r"(?:0[1-9]|1[0-2])"
_DAY = r"(?:0[1-9]|[12]\d|3[01])"
_YEAR = r"(?:19|20)\d{2}"
DASHED_DATE = re.compile(
    rf"{_YEAR}-{_MONTH}-{_DAY}|(?:{_MONTH}-{_DAY}|{_DAY}-{_MONTH})-{_YEAR}")

# What may sit between two account numbers in a list: a separator word or
# punctuation, nothing else ("12345678, 23456789", "12345678 and 23456789").
LIST_CONNECTOR = re.compile(r"\s*(?:,|;|&|\band\b|\bor\b)?\s*", re.IGNORECASE)


def _continues_list(text: str, last: Optional[int], start: int,
                    had_context: bool, cell_starts: Sequence[int] = ()) -> bool:
    """True when the gap from last to start is a valid list continuation.

    text        the full text being scanned
    last        end position of the previous accepted number, or None when
                there is no previous number
    start       start position of the candidate number
    had_context True when the previous number itself had account context
                (from a keyword, a column, or its own list entry)
    cell_starts sorted positions where a table cell starts a new column, so
                a list can't run into it (PDF pages only)

    Returns False immediately when last is None: without a previous number
    there is no list to continue.
    Returns True when the connector text between the two numbers contains a
    visible separator character (comma, semicolon, '&', 'and', 'or'): a real
    separator always starts or continues a list.
    Otherwise (blank space only, including newlines) returns had_context, so
    a space alone continues a list only when the previous number was itself
    labelled or already in a list.  This prevents an unlabelled known account
    from silently pulling in the value printed beside it in a table.
    A blank gap never continues a list into another column either: there the
    space separates two fields, not two entries of one list. A list that
    goes on straight down its own column has no cell start in between.
    """
    if last is None:
        # No previous number to chain from.
        return False
    between = text[last:start]
    # Gap contains characters that are not part of a list connector at all.
    if LIST_CONNECTOR.fullmatch(between) is None:
        return False
    # A real separator character: always a list regardless of prior context.
    if between.strip():
        return True
    # Blank only (spaces and/or newlines): continue only when prior context exists.
    if not had_context:
        return False
    # A cell starting between the two numbers puts them in different columns.
    at = bisect.bisect_right(cell_starts, last)
    crosses_cell = at < len(cell_starts) and cell_starts[at] <= start
    return not crosses_cell


def _overlaps(start: int, end: int, spans: Iterable[Finding]) -> bool:
    """True if [start, end) overlaps any finding's span."""
    return any(start < f.end and f.start < end for f in spans)


def blank_out(text: str, spans: Iterable[Finding]) -> str:
    """text with the characters of spans blanked: the same length, so positions fit.

    For looking for numbers beside something already taken. In "4433 2211
    212 34 5678" the SSN's first group would otherwise be read as the end of
    the account before it. The blank is neither a space, a digit nor a letter,
    so no number is read across it.
    """
    out, done = [], 0
    for span in sorted(spans, key=lambda f: f.start):
        if span.end > done:
            start = max(span.start, done)
            out += [text[done:start], "\0" * (span.end - start)]
            done = span.end
    return "".join(out) + text[done:]


class SpanLookup:
    """Answers questions about many findings without looking at each of them.

    The start and end positions are sorted once; each question is then a
    binary search. The findings may overlap each other.
    """

    def __init__(self, findings: Iterable[Finding]):
        findings = list(findings)
        self._starts = sorted(f.start for f in findings)
        self._ends = sorted(f.end for f in findings)

    def overlaps(self, start: int, end: int) -> bool:
        """True if [start, end) overlaps any of the findings.

        Of the findings that start before `end`, the ones that also end at or
        before `start` don't touch it. If there are others, they overlap.
        """
        return bisect.bisect_left(self._starts, end) > bisect.bisect_right(self._ends, start)

    def last_end(self, position: int) -> Optional[int]:
        """Where the nearest finding ending at or before position ends, or None."""
        index = bisect.bisect_right(self._ends, position) - 1
        return self._ends[index] if index >= 0 else None


# Up to 3 capitals right before a number, only a space, "_" or long dash between:
# "AB 1234567" may be the account AB1234567 or 1234567. Small letters are not looked at: too
# many ordinary words in too many languages are that short ("de", "von", "til").
_LETTERS_BEFORE = re.compile(rf"(?<![^\W_]|[/.&'])([A-Z]{{1,3}})[ _{_LOOSE_DASH}]$")
# The same few capitals when they are a word of their own.
_SHORT_WORDS = frozenset(
    ("a", "and", "as", "at", "by", "for", "id", "in", "is", "my", "new", "nr", "of", "old",
     "on", "or", "ref", "the", "to", "was"))


def _after_letters(text: str, start: int, words: Iterable[str]) -> bool:
    """True if letters that may be part of the number stand right before start.

    words  the keywords from settings: those are labels, not part of a number
    """
    match = _LETTERS_BEFORE.search(text, max(start - 4, 0), start)
    return bool(match) and match.group(1).lower() not in _SHORT_WORDS and not contains_keyword(
        match.group(1), (*words, *NUMBER_WORDS))


def _split_groups(raw: str, is_known: Callable[[str], bool],
                  min_digits: int) -> List[Tuple[int, int, bool]]:
    """Cut a number written in groups ("4433 2211 2026") at dictionary accounts.

    Returns (start, end, known) for each part, in order: a run of whole groups
    that is an account in the dictionary, the longest first, or what stands
    between two of those. One part means nothing was found inside. A run is
    at most MAX_SPACED_PIECES groups (36 digits), more than any account has, so
    the time grows with the length of the text and no faster.
    """
    groups = [match.span() for match in re.finditer(r"\d+", raw)]

    def known_end(first: int) -> Optional[int]:
        """Where the longest known run starting at group first ends, or None."""
        for last in range(min(len(groups), first + MAX_SPACED_PIECES), first, -1):
            digits = digits_only(raw[groups[first][0]:groups[last - 1][1]])
            if len(digits) >= min_digits and is_known(digits):
                return last
        return None

    parts, first, loose = [], 0, 0  # loose: the first group that is in no part yet
    while first < len(groups):
        last = known_end(first)
        if last is None:
            first += 1
            continue
        if loose < first:
            parts.append((groups[loose][0], groups[first - 1][1], False))
        parts.append((groups[first][0], groups[last - 1][1], True))
        first = loose = last
    if loose < len(groups):
        parts.append((groups[loose][0], groups[-1][1], False))
    return parts


def find_accounts(text: str, *, keywords: Iterable[str], exclude: Iterable[str],
                  min_digits: int, max_digits: int,
                  is_known: Callable[[str], bool],
                  column_is_account: bool = False,
                  skip: Iterable[Finding] = (),
                  lettered_ends: Iterable[int] = (),
                  cell_starts: Sequence[int] = ()) -> List[Finding]:
    """Find account numbers in text.

    keywords / exclude     account keywords and exclude words from settings
    min_digits/max_digits  length range for NEW account numbers
    is_known               is_known(digits) -> True if the dictionary has it
    column_is_account      the text sits under an account column header
    skip                   spans already taken (SSNs), blanked out first, so
                           they never match and no number runs into one
    lettered_ends          where account numbers with letters end in the same
                           text, sorted, so a list can go on from one
                           ("AB1234567, 12345678")
    cell_starts            where table cells start on a PDF page, so a space
                           between two cells isn't a list (see _continues_list)

    A candidate is accepted when (checked in this order):
      1. the dictionary knows it AND it is written with at least min_digits
         digits: accepted anywhere, with no keyword needed;
      1b. a number in groups of 4 with a dictionary account as some of its
         groups ("Account 4433 2211 2026"), when it has context as in rule 3
         or is made of such accounts only: those are accepted, and the groups
         between them count as numbers in the same list. Without context the
         whole may be something else (a card number): see find_inside;
      2. otherwise, if it is a dashed date (DASHED_DATE), it is rejected
         (with context, it still continues a list of accounts);
      3. otherwise it needs context, one of: the column is an account column;
         it follows an accepted account number in a list; an account keyword
         is just before it (with no exclude word in between). A known number
         written short ("12345") is accepted this way, any length; an unknown
         one must be min..max digits long.

    List continuation: two numbers with a real separator (comma, semicolon,
    '&', 'and', 'or') between them always form a list.  Two numbers with only
    blank space between them form a list only when the first number itself had
    account context.  See _continues_list for the full rule.

    Why rule 2 exists: see DASHED_DATE.
    Why rule 1 has a length limit: the dictionary ignores leading zeros, so
    the entry 000012345 matches "12345". Without the limit every ZIP code or
    quantity equal to a short dictionary number would be replaced.
    """
    keywords, exclude = tuple(keywords), tuple(exclude)
    lettered_ends = list(lettered_ends)
    findings = []
    chain_end = None  # end of the last accepted number, for lists
    chain_context = False  # True when the last accepted number had account context

    def context(start: int, in_list: bool) -> bool:
        """True when this candidate itself has account context."""
        return bool(column_is_account or in_list
                    or keyword_before(text, start, keywords, ACCOUNT_KEYWORD_WINDOW, exclude))

    # Only the search is blanked: labels and lists are judged on the text itself,
    # where an SSN's digits stop both.
    for match in ACCOUNT_CANDIDATE.finditer(blank_out(text, skip)):
        start, end, raw = match.start(), match.end(), match.group(0)
        digits = digits_only(raw)
        known = is_known(digits)

        # Rule 1: a known number, written long enough, needs no context.
        if known and len(digits) >= min_digits:
            # Compute context before accepting, so the next number knows
            # whether this known number was itself labelled.  A known number
            # is accepted regardless, but chain_context must be accurate so
            # _continues_list can decide whether a later blank-separated
            # value may follow.
            in_list = (_continues_list(text, chain_end, start, chain_context, cell_starts)
                       or _follows_other_kind(text, start, lettered_ends))
            chain_context = context(start, in_list)
            findings.append(Finding(start, end, "account", raw, known=True))
            chain_end = end
            continue

        in_list = (_continues_list(text, chain_end, start, chain_context, cell_starts)
                   or _follows_other_kind(text, start, lettered_ends))
        has_context = context(start, in_list)

        # Rule 1b: a known number as some of the groups. A group with "_" on its
        # other side ("ref_2026 4433 2211") belongs to that word instead.
        parts = _split_groups(raw, is_known, min_digits) if " " in raw else []
        beside = [i for i, group in ((0, text[start - 1:start]), (-1, text[end:end + 1]))
                  if group == "_" and parts and not parts[i][2] and " " not in raw[slice(*parts[i][:2])]]
        unknown = sum(not part[2] for part in parts)
        if len(parts) > unknown and (has_context or unknown == len(beside)):
            for part_start, part_end, part_known in parts:
                part = raw[part_start:part_end]
                if part_known or min_digits <= len(digits_only(part)) <= max_digits:
                    findings.append(Finding(start + part_start, start + part_end, "account", part,
                                            known=part_known, reason="" if part_known else "list"))
            chain_end, chain_context = end, has_context
            continue

        # Rule 2: a dashed date is never a new account number. If it has
        # account context it is skipped but keeps a list going, so in
        # "Accounts: 2026-01-15, 87654321" the second number is still found.
        # When this number is accepted (or a dashed date has context) the
        # chain continues with known context, so set chain_context = True.
        # If has_context is False and chain_end is set to None below,
        # chain_context is ignored until chain_end becomes non-None again.
        chain_context = True
        if DASHED_DATE.fullmatch(raw):
            chain_end = end if has_context else None
            continue

        # Rule 3: everything else needs context and (if new) the right length.
        if (not known and not min_digits <= len(digits) <= max_digits) or not has_context:
            chain_end = None
            continue
        # Reason reflects which kind of context was present.
        _reason = "column" if column_is_account else "list" if in_list else "label"
        if not known and _after_letters(text, start, (*keywords, *exclude)):
            _reason = "after_letters"
        findings.append(Finding(start, end, "account", raw, known=known, reason=_reason))
        chain_end = end

    return findings


# ---------------------------------------------------------------------------
# Account numbers with letters (AB1234567, 12-AB-34567)
# ---------------------------------------------------------------------------

# How sure a NEW account number with letters must be, from settings
# [accounts] with_letters. A value with letters is far more often something
# else (an invoice, a product code, a reference) than a digits-only one, so
# the rules are stricter than for digits:
# (Found means suspected and listed, never replaced.)
#   off      never found as new (dictionary entries are still replaced)
#   column   only in a column headed "Account Number" / "Acct No" / "Account #"
#   review   like digits: column, account keyword, or a list of accounts
#   keyword  the same result, kept for older settings files. Inside this
#            module it returns such a value with the accounts, not under review
LETTERED_POLICIES = ("off", "column", "review", "keyword")

# A new account number with letters needs at least this many digits, so
# words and codes like "SAVINGS2", "COVID-19" or "Q3FY24" are never taken.
LETTERED_MIN_DIGITS = 4

# A run of letters and digits, optionally joined by single dashes. The same
# boundaries as ACCOUNT_CANDIDATE, so money ($AB...) and decimals are left
# alone, and "ref_AB12345" holds the code AB12345.
LETTERED_CANDIDATE = re.compile(
    r"(?<![^\W_]|[\-/$€£¥])(?<!\d,)(?<!\d\.)"
    r"[^\W_]+(?:-[^\W_]+)*"
    r"(?![^\W_]|[\-/]|[.,]\d)"
)

# Codes (as in LETTERED_CANDIDATE) separated by single spaces, "_" or long dashes. Only used
# to find DICTIONARY entries written that way ("AB 1234567"): a new number
# is never read across one, since "Account AB 1234567" may be two things.
_SPACED_RUN = re.compile(
    r"(?<![^\W_]|[\-/$€£¥])(?<!\d,)(?<!\d\.)"
    rf"[^\W_]+(?:[- _{_LOOSE_DASH}][^\W_]+)*"
    r"(?![^\W_]|[\-/]|[.,]\d)"
)

# Most space-separated pieces one account number is read across. An IBAN
# printed in groups of four has up to nine.
MAX_SPACED_PIECES = 9

# Dates that hold letters, which are never NEW account numbers (the same
# reason as DASHED_DATE): 15-Jan-2024, 15Jan24, 2024-Jan-15, Jan-15-2024, and
# a date followed by a time (2024-01-15T10, 20240115T103000Z).
_MONTH_NAME = (r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?"
               r"|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)")
_DAY_NUMBER = r"(?:0?[1-9]|[12]\d|3[01])(?:st|nd|rd|th)?"
LETTERED_DATE = re.compile(
    rf"{_DAY_NUMBER}-?{_MONTH_NAME}-?(?:{_YEAR}|\d{{2}})"
    rf"|{_YEAR}-?{_MONTH_NAME}-?{_DAY_NUMBER}"
    rf"|{_MONTH_NAME}-?{_DAY_NUMBER}-{_YEAR}"
    rf"|{_YEAR}(?:-{_MONTH}-{_DAY}|{_MONTH}{_DAY})T\d{{2,6}}(?:-?\d{{2}})*Z?",
    re.IGNORECASE)

# Words, in a column header or a file name, that say a NUMBER follows.
NUMBER_WORDS = ("number", "no", "num", "nbr", "#")


def is_account_number_header(header: str, keywords: Iterable[str],
                             exclude: Iterable[str]) -> bool:
    """True for a header like "Account Number", "Acct No" or "Account #".

    Stricter than an account column: "Account ID", "Account Type" or
    "Account Holder" also name an account, but hold IDs (ACCT1), words
    ("Checking") or names, which must never be taken for numbers with
    letters. A header with "id" in it is never one ("Account ID Number").
    """
    exclude = tuple(exclude)
    return (contains_keyword(header, keywords)
            and contains_keyword(header, NUMBER_WORDS)
            and not contains_keyword(header, ("id",))
            and not (exclude and contains_keyword(header, exclude)))


# What follows the keyword in a heading that names the number itself: nothing
# ("Account"), or straight away "#" or a word for number ("Acct No.").
_NAMES_NUMBER = (r"(?:[^a-z0-9]*$"
                 r"|[^a-z0-9#]*(?:#|(?:numbers?|nos?|num|nbr|id)(?![a-z0-9])))")

# US phone layouts: 555-123-4567, 555.123.4567, (555) 123-4567, (555)-123-4567,
# +1 555 123 4567. Never listed when unlabelled. Trade-off: an account number
# written in the same 3-3-4 layout is not listed either; with a label
# ("Account 555-123-4567") it is, since labelled numbers are always found
# whatever their layout.
PHONE_SHAPE = re.compile(
    r"(?<![^\W_]|-)(?:\+?1[ .\-]?)?(?:\(\d{3}\) ?"
    rf"(?:[-.{_LOOSE_DASH}] ?)?|\d{{3}}[ .\-])\d{{3}}[ .\-]\d{{4}}(?![^\W_]|-)")

# ZIP+4: 12345-6789.
_ZIP_PLUS_4 = re.compile(r"\d{5}-\d{4}")


def names_number_column(heading: str, keywords: Iterable[str],
                        exclude: Iterable[str]) -> bool:
    """True if a printed heading says the column holds the number itself.

    Used for headings found by position on a PDF page, where a title such as
    "Account Summary" can sit above a table just like a heading does. So the
    keyword must end the heading ("From Account") or be followed at once by a
    word for number ("Account Number", "Acct #"). "Account Activity Reference
    Number" and "Account Type" are not headings of account numbers.
    """
    if contains_keyword(heading, exclude):
        return False
    lowered = heading.lower()
    return any(re.search(_word_pattern(keyword) + _NAMES_NUMBER, lowered)
               for keyword in keywords)


def is_phone_or_zip(text: str) -> bool:
    """True if the whole text is laid out like a phone number or a ZIP+4."""
    return bool(PHONE_SHAPE.fullmatch(text) or _ZIP_PLUS_4.fullmatch(text))


# A run of letters and digits joined by optional single dashes; each such run
# is one "token" for has_code().
_CODE_TOKEN = re.compile(r"[^\W_]+(?:-[^\W_]+)*")


def is_bare_heading(text: str, keywords: Iterable[str]) -> bool:
    """True when text says only "account" or "SSN" (or "Account Number").

    Lower-cases text, then strips each keyword using _word_pattern, longest
    first (so "account number" goes before "account"), counting matches.
    Then strips NUMBER_WORDS without counting. Returns True when at
    least one keyword matched and no alphanumeric character remains.

    True:  "Account", "Account Number", "Acct #", "SSN".
    False: "Account Number Report", "Checking Account",
           "Account Statement 2026", "Number".
    """
    lowered = text.lower()
    # Longest keyword first, so a short one can't leave part of a longer one.
    sorted_keywords = sorted(keywords, key=len, reverse=True)
    matched = 0
    for k in sorted_keywords:
        new_text, n = re.subn(_word_pattern(k), " ", lowered)
        if n:
            matched += n
            lowered = new_text
    # Strip number-header words without counting: "Account Number" and
    # "Account" are both bare headings; "Number" alone is not.
    for k in NUMBER_WORDS:
        lowered = re.sub(_word_pattern(k), " ", lowered)
    return matched > 0 and not any(ch.isalnum() for ch in lowered)


# Words a data row holds where a value is missing. None of them labels a
# column, so they always mean data.
_EMPTY_VALUE_WORDS = frozenset(("n/a", "na", "none", "nil", "null", "unknown", "tbd"))
# These can be column labels too ("Pending", "Closed"), so they count only next
# to a keyword: "Account closed".
_ACCOUNT_STATE_WORDS = frozenset(("pending", "closed"))


def is_empty_value(text: str, keywords: Iterable[str] = ()) -> bool:
    """True for text standing in for a missing number, not labelling a column.

    keywords  words that may stand beside it ("account"); none by default

    True:  "n/a", "None"; with keywords also "Account closed".
    False: "Closed", "Account", "Account ID", "Order No", "".
    """
    lowered = text.lower()
    allowed = _EMPTY_VALUE_WORDS
    for k in sorted(keywords, key=len, reverse=True):
        lowered, found = re.subn(_word_pattern(k), " ", lowered)
        if found:
            allowed = _EMPTY_VALUE_WORDS | _ACCOUNT_STATE_WORDS
    words = [word.strip(".,;:()-") for word in lowered.split()]
    words = [word for word in words if word]
    return bool(words) and all(word in allowed for word in words)


def has_code(text: str) -> bool:
    """True if any token in text looks like an alphanumeric code.

    A token is a run of letters/digits joined by single dashes, matching
    ``[^\\W_]+(?:-[^\\W_]+)*``. It is a code when it contains at least one
    letter and at least LETTERED_MIN_DIGITS digits, e.g. "AB1234".

    True: "AB1234". False: "Address 1", "2026 Balance".
    """
    for m in _CODE_TOKEN.finditer(text):
        token = m.group(0)
        if has_letters(token) and sum(ch.isdigit() for ch in token) >= LETTERED_MIN_DIGITS:
            return True
    return False


def _lettered_shape_ok(chars: str, min_digits: int, max_digits: int) -> bool:
    """A new account number with letters: right length, enough digits."""
    digit_count = sum(ch.isdigit() for ch in chars)
    return (min_digits <= len(chars) <= max_digits
            and digit_count >= LETTERED_MIN_DIGITS)


def _lettered_kind(raw: str, is_known: Callable[[str], bool], is_id: Callable[[str], bool],
                   min_digits: int, max_digits: int) -> str:
    """What one LETTERED_CANDIDATE is, whatever stands around it.

    Shared by find_lettered_accounts (rules 1 to 5) and find_beside_lettered,
    so both judge a value the same way. Gives:
      "none"   not a mix of letters and digits: a word or a plain number
      "known"  in the dictionary
      "date"   a date with letters in it (LETTERED_DATE)
      "other"  one of our own IDs, or the wrong length for an account
      "new"    could be an account number that isn't in the dictionary
    """
    chars = account_chars(raw)
    if not has_letters(chars) or not any(ch.isdigit() for ch in chars):
        return "none"
    if is_known(raw):
        return "known"
    if LETTERED_DATE.fullmatch(raw) is not None:
        return "date"
    if is_id(raw) or not _lettered_shape_ok(chars, min_digits, max_digits):
        return "other"
    return "new"


def is_new_lettered(raw: str, is_known: Callable[[str], bool], is_id: Callable[[str], bool],
                    min_digits: int, max_digits: int) -> bool:
    """True if raw could be an account number with letters that isn't known yet."""
    return _lettered_kind(raw, is_known, is_id, min_digits, max_digits) == "new"


def _follows_other_kind(text: str, start: int, ends: List[int]) -> bool:
    """True if an account of the other kind ends just before start, in a list.

    The two kinds are digits-only and with letters, each found by its own
    function. ends are the other kind's end positions, sorted. Needs a real
    separator (", " or "and"): with only a space between them ("12345678
    INV20240115" in a table row) the second value is usually another field.
    """
    index = bisect.bisect_right(ends, start) - 1
    if index < 0:
        return False
    between = text[ends[index]:start]
    return bool(between.strip()) and LIST_CONNECTOR.fullmatch(between) is not None


def find_spaced_known(text: str, is_known: Callable[[str], bool],
                      min_digits: int) -> List[Finding]:
    """Find dictionary entries with letters written with spaces, "_" or long dashes.

    "AB 1234567" and "AB 1234 567" are the dictionary's AB1234567. Each run
    of codes separated by one of those is tried piece by piece, the longest
    match first; a match starts and ends at whole pieces, so "XAB 1234567"
    is not one. Only values of at least min_digits letters and digits, with
    both kinds in them, are looked up.
    """
    findings = []
    for run in _SPACED_RUN.finditer(text):
        # (start, end, letters and digits) of each separated piece.
        pieces, at = [], run.start()
        for piece in re.split(f"[ _{_LOOSE_DASH}]", run.group(0)):
            pieces.append((at, at + len(piece), account_chars(piece)))
            at += len(piece) + 1
        if len(pieces) < 2 or not any(ch.isdigit() for _, _, chars in pieces for ch in chars):
            continue
        first = 0
        while first < len(pieces) - 1:
            step = 1
            for last in range(min(len(pieces), first + MAX_SPACED_PIECES), first + 1, -1):
                chars = "".join(p[2] for p in pieces[first:last])
                if (len(chars) >= min_digits and has_letters(chars)
                        and any(ch.isdigit() for ch in chars) and is_known(chars)):
                    start, end = pieces[first][0], pieces[last - 1][1]
                    findings.append(Finding(start, end, "account", text[start:end], known=True))
                    step = last - first  # go on after the match
                    break
            first += step
    return findings


def find_lettered_accounts(text: str, *, keywords: Iterable[str], exclude: Iterable[str],
                           min_digits: int, max_digits: int,
                           is_known: Callable[[str], bool],
                           is_id: Callable[[str], bool],
                           policy: str,
                           column_is_account_number: bool = False,
                           digit_accounts: Iterable[Finding] = (),
                           cell_starts: Sequence[int] = ()) -> tuple:
    """Find account numbers that mix letters and digits.

    Returns (findings, review), in both of which new numbers are only listed:
    findings are kind "account" (dictionary entries, marked known, and new
    numbers); review are new ones of kind "review".

    min_digits/max_digits  length range (letters + digits) for NEW numbers
    is_known               is_known(text) -> True if the dictionary has it
    is_id                  is_id(text) -> True if it is (or looks like) one
                           of our own replacement IDs (ACCT1)
    policy                 one of LETTERED_POLICIES
    column_is_account_number  the text sits under an account NUMBER header
                           (see is_account_number_header)
    digit_accounts         what find_accounts found in the same text, so a
                           list can go on from one ("12345678, AB1234567")
    cell_starts            as for find_accounts

    Rules, in order:
      1. Only values with at least one letter AND one digit; digits-only
         numbers are find_accounts' job.
      2. Known to the dictionary and at least min_digits characters long:
         replaced anywhere, whatever the policy, also when written with
         spaces ("AB 1234567", see find_spaced_known).
      3. Our own IDs (ACCT1, and any ID already in the dictionary) are
         never new account numbers, so a second run over scrubbed output
         changes nothing.
      4. A date with letters in it (LETTERED_DATE: 15-Jan-2024) is never a
         new account number, but keeps a list going.
      5. A NEW value must be min..max characters with at least
         LETTERED_MIN_DIGITS digits, then needs context as the policy says.
         A known value written short is replaced only with context.
         Context is a keyword, column, or following another account in a
         list. A value listed for review keeps the list going too, so every
         account in it is listed, not just the first.
      6. A value right after an account, with only blanks between and no
         context, is listed for review under "review" and "keyword": nothing
         says it is an account, but nobody would hear of it otherwise.

    List continuation: same rule as find_accounts: blank space alone
    continues a list only when the previous number had account context.
    See _continues_list for the full rule.

    No SSN can sit inside one of these values: a formatted SSN never
    touches a letter, digit or dash, and a value here has no spaces.
    """
    keywords, exclude = tuple(keywords), tuple(exclude)
    findings, review = find_spaced_known(text, is_known, min_digits), []
    spaced = tuple(findings)
    digit_ends = sorted(f.end for f in digit_accounts if not _overlaps(f.start, f.end, spaced))
    chain_end = None  # end of the last accepted or listed value, for lists
    chain_context = False  # True when the last accepted value had account context

    def context(start: int, in_list: bool) -> bool:
        """True when this candidate itself has account context."""
        return bool(column_is_account_number or in_list
                    or keyword_before(text, start, keywords, ACCOUNT_KEYWORD_WINDOW, exclude))

    for match in LETTERED_CANDIDATE.finditer(text):
        start, end, raw = match.start(), match.end(), match.group(0)
        # A list can go on from a number find_spaced_known took, too.
        # It has context if it is labelled or in a list itself, so look at the
        # number before it first ("Acct 11112222, AB 1234567 CD7654321").
        for taken in spaced:
            if taken.end <= start and (chain_end is None or taken.end > chain_end):
                in_list = (_continues_list(text, chain_end, taken.start, chain_context, cell_starts)
                           or _follows_other_kind(text, taken.start, digit_ends))
                chain_context = context(taken.start, in_list)
                chain_end = taken.end
        if _overlaps(start, end, spaced):
            continue  # part of a dictionary entry written with spaces
        kind = _lettered_kind(raw, is_known, is_id, min_digits, max_digits)
        if kind == "none":
            continue
        known = kind == "known"
        if known and len(account_chars(raw)) >= min_digits:
            # Compute context before accepting, so the next number knows
            # whether this known number was itself labelled.
            in_list = (_continues_list(text, chain_end, start, chain_context, cell_starts)
                       or _follows_other_kind(text, start, digit_ends))
            chain_context = context(start, in_list)
            findings.append(Finding(start, end, "account", raw, known=True))
            chain_end = end
            continue
        if kind == "other":
            chain_end = None
            continue
        if policy == "off" and not known:
            continue
        in_list = (_continues_list(text, chain_end, start, chain_context, cell_starts)
                   or _follows_other_kind(text, start, digit_ends))
        by_keyword = bool(in_list or keyword_before(
            text, start, keywords, ACCOUNT_KEYWORD_WINDOW, exclude))
        # Right after an account with only blanks between, but no list: too
        # little to call it likely, enough to ask a person (rule 6).
        beside = (not by_keyword and chain_end is not None
                  and LIST_CONNECTOR.fullmatch(text[chain_end:start]) is not None)
        # Only a value with context of its own passes it on to the next.
        chain_context = bool(column_is_account_number or by_keyword)
        if kind == "date":
            chain_end = end if by_keyword or beside else None
            continue
        if column_is_account_number or (by_keyword and (known or policy == "keyword")):
            # Reason reflects which kind of context was present.
            _acc_reason = "column" if column_is_account_number else "list" if in_list else "label"
            findings.append(Finding(start, end, "account", raw, known=known, reason=_acc_reason))
            chain_end = end
        elif (by_keyword and policy == "review") or (
                beside and policy in ("review", "keyword")):
            # "beside" only when the value has no context of its own.
            if beside and not by_keyword:
                _rev_reason = "beside"
            elif in_list:
                _rev_reason = "list"
            else:
                _rev_reason = "label"
            review.append(Finding(start, end, "review", raw, reason=_rev_reason))
            chain_end = end
        else:
            chain_end = None

    return findings, review


# ---------------------------------------------------------------------------
# Dictionary accounts inside something longer
# ---------------------------------------------------------------------------

# Letters and digits with what can join them into one number written in parts.
_PIECE = re.compile(r"[^\W_]+")
_PIECE_RUN = re.compile(r"[^\W_]+(?:[- _][^\W_]+)*")

# Groups of 4 digits, as in ACCOUNT_CANDIDATE, but also separated by "_".
_FOURS = re.compile(r"(?<![^\W_]|[-/])\d{4}(?:[ _]\d{4})+(?:[ _]\d{1,4})?(?![^\W_]|[-/])")

# What belongs to one written value: pieces joined by "-" or "/", or by "." or
# "," between two digits (44332211-2026, 44332211/2026).
_WRITTEN_VALUE = re.compile(r"[^\W_]+(?:(?:[-/]|(?<=\d)[.,](?=\d))[^\W_]+)*")

# The letters-only and digits-only parts of a piece: Stmt44332211.
_PARTS = re.compile(r"\d+|[^\W\d_]+")
_CURRENCY = frozenset("$€£¥")


def _around(spans: List[Tuple[int, int]], position: int) -> Optional[Tuple[int, int]]:
    """The one of spans (sorted, not overlapping) that holds position, or None."""
    index = bisect.bisect_right(spans, (position, float("inf"))) - 1
    return spans[index] if index >= 0 and position < spans[index][1] else None


def find_inside(text: str, is_known: Callable[[str], bool], min_digits: int) -> List[Finding]:
    """Dictionary accounts the other functions could not take as a number of their own.

    text  the normalised text, with everything already replaced blanked out
          (see blank_out)

    An account counts where it stands as whole groups: "44332211-2026",
    "4433 2211 5566 7788" and "KX 4455667-1" hold one, "443322112026" does
    not. So do an amount ("$44332211", "44332211.50") and letters glued to it
    ("Stmt44332211", "KX-4455667USD"). The whole may be something else, such
    as a card number, so it is not replaced: it is returned whole, not known,
    with the reason "contains", for a person to decide. When nothing longer is
    there ("-44332211") the account itself is returned, known. Dashed dates
    are left out.
    """
    matches = []
    for run in _PIECE_RUN.finditer(text):
        if not any(ch.isdigit() for ch in run.group(0)):
            continue
        pieces = [match.span() for match in _PIECE.finditer(text, *run.span())]
        first = 0
        while first < len(pieces):
            step = 1
            for last in range(min(len(pieces), first + MAX_SPACED_PIECES), first, -1):
                start, end = pieces[first][0], pieces[last - 1][1]
                if _is_known_run(text, pieces[first:last], is_known, min_digits):
                    matches.append((start, end))
                    step = last - first  # go on after the match
                    break
            else:
                matches += _known_part(text, pieces[first:first + MAX_SPACED_PIECES],
                                       is_known, min_digits)
            first += step
    if not matches:
        return []

    values = [match.span() for match in _WRITTEN_VALUE.finditer(text)]
    groups = [match.span() for match in _FOURS.finditer(text)]
    found = []
    for start, end in matches:
        # The whole of what it is part of, on both sides.
        around = [_around(values, start), _around(values, end - 1)]
        if not has_letters(text[start:end]):
            around.append(_around(groups, start))
        whole_start = min(span[0] for span in around if span)
        whole_end = max(span[1] for span in around if span)
        if DASHED_DATE.fullmatch(text, whole_start, whole_end):
            continue  # "2024-01" in 2024-01-15 is no account 202401
        if text[max(whole_start - 1, 0)] in _CURRENCY:
            whole_start -= 1
        known = (whole_start, whole_end) == (start, end)
        if found and whole_start < found[-1].end:
            # A second account in the same longer number: list that once.
            last = found.pop()
            whole_start, whole_end = min(last.start, whole_start), max(last.end, whole_end)
        found.append(Finding(whole_start, whole_end, "account", text[whole_start:whole_end],
                             known=known, reason="" if known else "contains"))
    return found


# An SSN's shape, and 9 digits, with no digit touching them. Unlike
# SSN_FORMATTED and NINE_DIGITS, letters and dashes may.
_SSN_SHAPE = re.compile(r"(?<!\d)\d{3}([- ])\d{2}\1\d{4}(?!\d)")
_NINE_IN_A_ROW = re.compile(r"(?<!\d)\d{9}(?!\d)")
# The letters joined to a number: "SSN" in "SSN", "SSN-" and "CD8800113SSN".
_LAST_WORD = re.compile(r"([^\W\d_]*)[-/]*$")


def find_ssn_inside(text: str, keywords: Iterable[str], column_is_ssn: bool = False) -> List[Finding]:
    """What could be an SSN with more letters or digits joined to it.

    text  the normalised text, with everything already replaced blanked out
          (see blank_out)
    The rest is as for find_bare_ssns.

    "123-45-6789-01" and "ID-123-45-6789" may be other numbers, so they are
    not replaced, but nobody should have to guess that they were left. Plain
    9 digits ("123456789-01") count only with an SSN label, which may also be
    joined to them ("SSN123456789"). So does an SSN that only a dash joins to
    something replaced ("44332211-123-45-6789" in a table cell). Returns the
    whole of what is written, kind "review", reason "ssn_inside".
    """
    keywords = tuple(keywords)
    shapes = [match.span() for match in _SSN_SHAPE.finditer(text)]
    plain = [match.span() for match in _NINE_IN_A_ROW.finditer(text)]
    if not shapes and not plain:
        return []
    values = [match.span() for match in _WRITTEN_VALUE.finditer(text)]
    found = []
    for start, end in sorted(shapes + plain):
        if not is_valid_ssn(digits_only(text[start:end])):
            continue
        whole_start = min(_around(values, start)[0], start)
        whole_end = max(_around(values, end - 1)[1], end)
        if (start, end) in plain and not (
                column_is_ssn or _LAST_WORD.search(text[whole_start:start])[1].lower() in keywords
                or keyword_before(text, whole_start, keywords, SSN_KEYWORD_WINDOW)):
            continue
        if found and whole_start < found[-1].end:
            whole_start = found.pop().start  # two in the same number: list it once
        found.append(Finding(whole_start, whole_end, "review", text[whole_start:whole_end],
                             reason="ssn_inside"))
    return found


def ssn_to_confirm(written: str, labelled: bool) -> str:
    """The 9-digit string to use if this sighting is approved as an SSN, or "".

    written   the sighting's original text (as found in the document)
    labelled  True when the sighting's reason is ssn_elsewhere, ssn_inside
              or ssn_label (the user already has context that it is an SSN)

    Steps:
      1. Letters in written and not labelled → "" (AB234567890 may be a code).
      2. Work on reading_form(written) and its digits_only.
      3. Exactly 9 digits, and labelled or is_valid_ssn → those digits.
      4. Labelled with 7 or 8 digits → zfill(9) (leading zeros were lost).
      5. Otherwise look for _SSN_SHAPE and _NINE_IN_A_ROW patterns in the
         reading form; if exactly one distinct valid value is found, use it.
      6. Final check: find_confirmed_ssns must find the value in the reading
         form; otherwise the scrubber would not replace it. Returns "" if not.
    """
    # Step 1: reject letter-containing values that are not labelled.
    if has_letters(written) and not labelled:
        return ""
    # Step 2: work on the reading form.
    text = reading_form(written)
    d = digits_only(text)
    # Step 3: exactly 9 digits (labelled always accepted; unlabelled need validity).
    if len(d) == 9 and (labelled or is_valid_ssn(d)):
        value = d
    # Step 4: labelled with 7 or 8 digits (a cell dropped its leading zeros).
    elif labelled and len(d) in (7, 8):
        value = d.zfill(9)
    # Step 5: look for a single valid SSN inside the written text.
    else:
        matches: set = set()
        for m in _SSN_SHAPE.finditer(text):
            d_m = digits_only(m.group())
            if is_valid_ssn(d_m):
                matches.add(d_m)
        for m in _NINE_IN_A_ROW.finditer(text):
            d_m = digits_only(m.group())
            if is_valid_ssn(d_m):
                matches.add(d_m)
        if len(matches) != 1:
            return ""
        value = next(iter(matches))
    # Step 6: verify the scrubber can find the value in the written text.
    if not find_confirmed_ssns(text, {value}):
        return ""
    return value


# Dates in every common layout, for telling them from numbers in odd layouts.
_M, _D = r"(?:0?[1-9]|1[0-2])", r"(?:0?[1-9]|[12]\d|3[01])"
_MONTH_AND_DAY = rf"(?:{_M}/{_D}|{_D}/{_M})"
_DATE = "|".join(
    [rf"{_YEAR}{gap}{_M}{gap}{_D}|(?:{_M}{gap}{_D}|{_D}{gap}{_M}){gap}(?:{_YEAR}|\d{{2}})"
     for gap in ("/", r"\.", r"\. ", "-")]
    + [rf"{_M}/{_YEAR}|{_YEAR}/(?:{_M}|{_YEAR})|{_D}/{_MONTH_NAME}/(?:{_YEAR}|\d{{2}})"])
_TIME = r"\d{1,2}:\d{2}(?::\d{2}(?:[.,]\d{1,6})?)?Z?"
# One date, with a time after it, or a range: 1/1/2024-1/31/2024, 01/01-01/31/2024.
_ANY_DATE = re.compile(
    rf"(?:{_DATE}|{_MONTH_AND_DAY}) ?- ?(?:{_DATE}|{_MONTH_AND_DAY})"
    rf"|(?:{_DATE})(?:[T ]{_TIME})?", re.IGNORECASE)
# Fewest digits of an SSN that lost its leading zeros.
_SHORTEST_SSN = 7


def _is_date(value: str) -> bool:
    """True for a date in any layout, or a range of dates (1/1/2024-1/31/2024)."""
    return bool(LETTERED_DATE.fullmatch(value) or _ANY_DATE.fullmatch(value))


# Signs that join two parts of a number when they stand between two digits.
# With "-", "/" and "\\", letters may be part of it too.
_ZERO_WIDTH = "\u00ad\u200b-\u200d\u2060\ufeff"
_JOINED_RUN = re.compile(
    rf"[^\W_]+(?:(?:[-/\\]|(?<=\d)[.,:'\u2019\u00b7_{_ZERO_WIDTH}](?=\d))[^\W_]+)*")
# Groups of digits, a few letters before the first at most, with a blank or
# almost any other sign between them:
# "912 34 5678", "(123) 45 6789", "1234 / 5678". Not what separates two entries
# of a list or two sentences: ", ", ";", "&", ". ".
_BLANK = r"[^\S\n\r\t\v\f]"
_SIGN = r"[^\w\s,;&.:$€£¥\0]"
_SPREAD_RUN = re.compile(
    rf"(?<![^\W_])(?:[^\W\d_]{{1,3}})?\d+(?:(?:{_BLANK}?{_SIGN}{_BLANK}?{_SIGN}?{_BLANK}?|{_BLANK}{{1,2}}|{_BLANK}[.:]{_BLANK}|[.,:_])\d+)+(?![^\W_])")
# What a number in an odd layout is left alone for. Nothing may be joined to it.
_APART, _ENDED = r"(?<![^\W_])(?<!\d[-./\\:,'])", r"(?![^\W_]|[-./\\:,']\d)"
_THOUSANDS = re.compile(_APART + r"\d{1,3}(?:,\d{3})+(?:\.\d+)?" + _ENDED)
_PLAIN_THINGS = tuple(re.compile(pattern, re.IGNORECASE) for pattern in (
    rf"{_APART}(?:{_ANY_DATE.pattern}){_ENDED}",
    rf"{_APART}{_TIME}{_ENDED}",
    # Only blanks between: "01 15 2024", "15 2024".
    rf"{_APART}(?<!\d )(?:{_YEAR} {_M} {_D}|(?:{_M} {_D}|{_D} {_M}|{_D}) {_YEAR}){_ENDED}(?! \d)",
    rf"(?<!\d[./\\:,])(?:{PHONE_SHAPE.pattern}){_ENDED}",
    rf"{_APART}(?<!-){_ZIP_PLUS_4.pattern}{_ENDED}(?!-| \d)",
    r"[$€£¥] ?\d[\d.,]*(?![\d.,]|[-/\\]\d)|(?<![\d.,])\d[\d.,]* ?[$€£¥](?! ?\d)",
    r"(?<![^\W_])(?<!\*)(?<!\*[ \-])\*(?:[*\- ]*\*)?[^\W_]{1,3}(?![^\W_])"))  # a masked account: ***789
# 1234.56 and 0.4375: a small decimal, not an account.
_SMALL_DECIMAL = re.compile(r"(\d+)[.,]\d{1,2}|\d{1,3}\.\d+")


def find_labelled_rest(text: str, *, covered: Iterable[Finding], parts: Iterable[Finding],
                       listing: Iterable[Finding], ssns: Iterable[Finding],
                       ssn_label: Callable[[Finding], bool],
                       digits_label: Callable[[Finding], bool],
                       letters_label: Callable[[Finding], bool],
                       is_known: Callable[[str], bool], min_digits: int, max_digits: int,
                       breaks: Iterable[int] = ()) -> List[Finding]:
    """The safety net: every labelled number that is neither replaced nor listed.

    text       the (normalised) text that was scrubbed
    covered    what is already replaced or listed in it for good
    parts      what is listed, but may be only a part of a longer number: the
               "332211" of "Account 44 332211". A finding here that overlaps
               one of them stands in for it
    listing    the accounts among them, which a list of accounts can go on from
    ssns       the SSNs among them. What follows one of them in a list is
               listed only if it is a dictionary account, has 9 digits, so may
               be an SSN, or is a value with letters ("beside", as in
               find_beside_lettered)
    ssn_label / digits_label / letters_label  whether a number is labelled as an
               SSN, or as an account without or with letters: by a word before
               it or a heading above
    breaks     where table cells start or end: no number is read across one

    The other functions know a number by its layout. This one takes whatever
    stands beside it or between its groups ("87654321/", "123.45.6789",
    "8765_4321"), as long as it is labelled or goes on a list. Left out are
    dates, times, phones, ZIP codes, amounts (with a currency sign or thousands
    separators) and small decimals, unless the digits are a dictionary account,
    or 9 digits labelled as an SSN.

    A new account right after its label stays as it is in "Account 87654321 15
    items". It gives way only to a dictionary account ("Account 443322 11") or
    to 9 digits labelled as an SSN.

    Returns findings of kind "review", never to be replaced. The reason is
    "ssn_label", "contains" for a dictionary account, "too_long", "beside", or "unclear"
    when nobody can say where the number starts and ends.
    """
    parts, breaks = list(parts), list(breaks)
    accounts = _account_list(text, listing, ssns, digits_label)
    after_ssn = SpanLookup(ssns)
    found: List[Finding] = []

    def without_plain(rest: str, seen: str, patterns: Sequence[Pattern[str]] = _PLAIN_THINGS) -> str:
        """rest without the dates, amounts and so on that stand in seen, cut at the cell edges."""
        plain = [m.span() for pattern in patterns for m in pattern.finditer(seen)]
        for m in _THOUSANDS.finditer(seen):
            nine = ("." not in m.group(0) and len(digits_only(m.group(0))) == 9
                    and ssn_label(Finding(*m.span(), "review", m.group(0))))
            if not nine and not is_known(m.group(0).split(".")[0]):
                plain.append(m.span())
        return blank_out(rest, [Finding(*span, "other", "") for span in plain])

    def follows(before: int, start: int) -> bool:
        """True if only what joins a list (", ", " and ") is between before and start."""
        between = text[before:start] if 0 <= before and start - before <= ACCOUNT_KEYWORD_WINDOW else ""
        return bool(between.strip() and LIST_CONNECTOR.fullmatch(between))

    def judge(start: int, end: int, last: int) -> bool:
        """List text[start:end] if it is labelled. last: where the one before it ends."""
        raw = text[start:end]
        digits, letters = len(digits_only(raw)), has_letters(raw)
        plain_layout = re.fullmatch(r"[^\W_]+(?:-[^\W_]+)*", raw)
        too_long = plain_layout and len(account_chars(raw)) > max_digits
        if digits < min_digits and not (too_long and digits >= LETTERED_MIN_DIGITS) or _is_date(raw):
            return False
        item = Finding(start, end, "review", raw, reason="ssn_label")
        # The digits that count: 1234.56 is an amount, not six digits.
        decimal = _SMALL_DECIMAL.fullmatch(raw)
        if decimal and (is_known(raw) or digits == 9 and ssn_label(item)):
            decimal = None  # no amount
        size = len(decimal.group(1) or "") if decimal else digits
        if not (size >= _SHORTEST_SSN and ssn_label(item)):
            if decimal and size < min_digits:
                return False
            known = _known_groups(raw, is_known, min_digits)
            in_list = follows(max(accounts.last_end(start) or -1, last), start)
            if in_list or (letters_label if letters else digits_label)(item):
                item = replace(item, reason="contains" if known
                               else "too_long" if too_long else "unclear")
            elif (known or digits == 9 or letters and plain_layout) and follows(
                    after_ssn.last_end(start) or -1, start):
                item = replace(item, reason="contains" if known else "beside" if letters else "ssn_label")
            else:
                return False
        found.append(item)
        return True

    def sweep(rest: str, judge: Callable[[int, int, int], bool], apart: bool) -> None:
        """Offer judge every number in rest: first what signs join, then groups.

        apart  True to take two long groups as two numbers: the second is listed already
        """
        last = -1
        for match in _JOINED_RUN.finditer(rest):
            if not any(ch.isdigit() for ch in match.group(0)):
                continue
            for start, end in _sensible_parts(rest, match.start(), match.end(), min_digits):
                if judge(start, end, last):
                    last = end
                    continue
                if has_letters(rest[start:end]):  # letters may not count; plain digits do
                    for piece in re.finditer(r"(?<![^\W_])\d+(?![^\W_])", rest[start:end]):
                        if judge(start + piece.start(), start + piece.end(), last):
                            last = start + piece.end()
        # Then what blanks and brackets hold apart, inside one table cell.
        rest = _cut_at(blank_out(rest, found), breaks)
        last = -1
        for match in _SPREAD_RUN.finditer(rest):
            for start, end in _long_apart(rest, *match.span(), min_digits) if apart else [match.span()]:
                if judge(start, end, last):
                    last = end

    # First the numbers that are wider than what is listed of them.
    rest = blank_out(text, covered)
    # Before the dates go: in "443322 11 04 2024" the account ends in what could be one.
    found += _cut_through(_cut_at(rest, breaks), parts, ssn_label, digits_label, is_known, min_digits)
    # A new account right after its label is out of reach from here on.
    loose = [p for p in parts if p.reason in _MAY_BE_A_PART]
    rest = blank_out(rest, found + [p for p in parts if p.reason not in _MAY_BE_A_PART])
    # A date beside a listed number is still a date; one joined to it is not.
    alone = blank_out(rest, [p for p in loose if not _JOINED_BEFORE.search(text, max(p.start - 2, 0), p.start)
                             and not _JOINED_AFTER.match(text, p.end)])
    wide = without_plain(without_plain(rest, alone), rest, (PHONE_SHAPE,))
    spans, listed = SpanLookup(loose), {(p.start, p.end) for p in loose}
    sweep(wide, lambda start, end, last: spans.overlaps(start, end) and (start, end) not in listed
          and judge(start, end, last), True)
    # Then those of which nothing is listed yet.
    rest = blank_out(text, [*covered, *parts, *found])
    sweep(without_plain(rest, rest), judge, False)
    return found


def _cut_at(text: str, breaks: Iterable[int]) -> str:
    """text with a "\0" for the blank at each edge of a table cell: no number crosses it."""
    for at in breaks:
        if 0 < at < len(text) and text[at - 1].isspace():
            text = text[:at - 1] + "\0" + text[at:]
    return text


def _account_list(text: str, listing: Iterable[Finding], ssns: Iterable[Finding],
                  digits_label: Callable[[Finding], bool]) -> SpanLookup:
    """What a list of accounts can go on from: listing, and SSNs inside such a list.

    "Accounts 87654321, 123-45-6789, 8765/4322" is one. An SSN by itself starts none.
    """
    out: List[Finding] = []
    for item in sorted([*listing, *ssns], key=lambda f: f.start):
        if item.kind != "ssn" or digits_label(item) or out and LIST_CONNECTOR.fullmatch(
                text, min(out[-1].end, item.start), item.start):
            out.append(item)
    return SpanLookup(out)


# Joined to a digit by a sign, on the left or on the right.
_JOINED_BEFORE, _JOINED_AFTER = re.compile(r"\d[-./\\:,']$"), re.compile(r"[-./\\:,']\d")
# Listed for these reasons, a number may be the end of a longer labelled one, or
# the start of an SSN.
_MAY_BE_A_PART = ("unlabelled", "unlabelled_letters", "ssn_label")
# One group of digits, with the letters joined to it.
_GROUP = re.compile(r"[^\W_]*\d[^\W_]*")


def _cut_through(text: str, parts: List[Finding], ssn_label: Callable[[Finding], bool],
                 digits_label: Callable[[Finding], bool], is_known: Callable[[str], bool],
                 min_digits: int) -> List[Finding]:
    """Labelled numbers in groups, one of them listed as if it were the whole.

    In "Account No: 443322 11" the first group is listed as a new account, but
    the two are the dictionary account 44332211. In "Account or SSN: 123456 789"
    they are 9 digits that may be an SSN. text and the rest are as for
    find_labelled_rest; returns findings with reason "contains" or "ssn_label".
    """
    labelled = [p for p in parts if p.reason not in _MAY_BE_A_PART]
    spans = SpanLookup(labelled)
    found = []
    for match in _SPREAD_RUN.finditer(text):
        start, end = match.span()
        if not spans.overlaps(start, end):
            continue
        run = Finding(start, end, "review", match.group(0), reason="ssn_label")
        known = _known_groups(run.text, is_known, min_digits)
        if known:
            # With what is joined to it: "443322 11/01".
            first, last = start + known[0], start + known[1]
            while first > start and text[first - 1] not in ", " and not text[first - 1].isspace():
                first -= 1
            while last < end and text[last] != "," and not text[last].isspace():
                last += 1
            if spans.overlaps(first, last) or digits_label(run):
                found.append(Finding(first, last, "review", text[first:last], reason="contains"))
        elif len(digits_only(run.text)) == 9 and ssn_label(run):
            found.append(run)
    return found


def _known_groups(raw: str, is_known: Callable[[str], bool],
                  min_digits: int) -> Optional[Tuple[int, int]]:
    """Where neighbouring groups of raw make up a dictionary account, or None.

    "4433/2211/01" holds 44332211 in its first two groups. A match has at least
    min_digits digits, or is all of raw.
    """
    if is_known(raw):
        return 0, len(raw)
    groups = [m.span() for m in _GROUP.finditer(raw)]
    for first in range(len(groups)):
        for last in range(first, min(first + _MOST_GROUPS, len(groups))):
            start, end = groups[first][0], groups[last][1]
            if len(digits_only(raw[start:end])) >= min_digits and is_known(raw[start:end]):
                return start, end
    return None


# More groups than any way of writing an account has; keeps long rows of numbers fast.
_MOST_GROUPS = 20


def _long_apart(text: str, start: int, end: int, min_digits: int) -> List[Tuple[int, int]]:
    """Cut one _SPREAD_RUN between two groups that are both long enough alone.

    "1 87654321 76543210" is "1 87654321" and "76543210": two accounts, not one.
    """
    out = [(start, start)]
    before = 0  # digits in the group before
    for group in _GROUP.finditer(text, start, end):
        size = len(digits_only(group.group(0)))
        if before >= min_digits and size >= min_digits:
            out.append((group.start(), group.end()))
        else:
            out[-1] = (out[-1][0], group.end())
        before = size
    return out


def _sensible_parts(text: str, start: int, end: int, min_digits: int) -> List[Tuple[int, int]]:
    """Cut one _JOINED_RUN into what is one number each.

    Words at its ends are no part of it ("Account/87654321/closed"), except
    when joined by a dash ("AB-7654321/01"). Two long numbers with something
    other than a dash between them are two ("87654321,87654322").
    """
    parts: List[List[Tuple[int, int]]] = [[]]
    for piece in re.finditer(r"[^\W_]+(?:-[^\W_]+)*", text[start:end]):
        span = (start + piece.start(), start + piece.end())
        before = parts[-1][-1:]
        if before and all(sum(ch.isdigit() for ch in text[a:b]) >= min_digits for a, b in (before[0], span)):
            parts.append([])
        parts[-1].append(span)
    out = []
    for part in parts:
        numbers = [span for span in part if any(ch.isdigit() for ch in text[slice(*span)])]
        if numbers:
            out.append((numbers[0][0], numbers[-1][1]))
    return out


def find_ssn_column_rest(text: str) -> List[Finding]:
    """The numbers in a cell under an SSN heading that weren't replaced.

    text  the cell's normalised text, with what was replaced blanked out

    The heading says they are SSNs, though they aren't written like one:
    too many or too few digits, or an area that is never used. Dates and
    numbers too short for an SSN are left out ("ending 6789"). Findings are of
    kind "review", reason "ssn_label".
    """
    whole = re.fullmatch(r"\s*(\d[\d\- ]*\d)\s*", text)
    spans = [whole.span(1)] if whole else [m.span() for m in _WRITTEN_VALUE.finditer(text)]
    return [Finding(start, end, "review", text[start:end], reason="ssn_label")
            for start, end in spans
            if len(digits_only(text[start:end])) >= _SHORTEST_SSN and not _is_date(text[start:end])]


def _known_part(text: str, pieces: Sequence[Tuple[int, int]], is_known: Callable[[str], bool],
                min_digits: int) -> List[Tuple[int, int]]:
    """Where a dictionary account glued to letters starts in the first piece, if one does.

    It must be whole parts: digits have a letter or nothing on both sides,
    letters a digit or nothing. It may go on in the next pieces
    ("KX-4455667USD", "Stmt4433 2211"); there, at most two parts of the first
    and of the last piece are tried, enough for letters and digits. Returns no
    span or one.
    """
    parts = [match.span() for match in _PARTS.finditer(text, *pieces[0])]
    for last in range(len(pieces) - 1, 0, -1):
        ends = [match.end() for match in _PARTS.finditer(text, *pieces[last])][:2]
        for start, _ in parts[-2:]:
            for end in ends:
                spans = [(start, pieces[0][1]), *pieces[1:last], (pieces[last][0], end)]
                if _is_known_run(text, spans, is_known, min_digits):
                    return [(start, end)]
    if len(parts) < 2:
        return []
    for size in range(min(len(parts), MAX_SPACED_PIECES), 0, -1):  # the longest first
        for first in range(len(parts) - size + 1):
            span = (parts[first][0], parts[first + size - 1][1])
            if _is_known_run(text, [span], is_known, min_digits):
                return [span]
    return []


def _is_known_run(text: str, pieces: Sequence[Tuple[int, int]],
                  is_known: Callable[[str], bool], min_digits: int) -> bool:
    """True if these neighbouring pieces, read as one number, are in the dictionary.

    Digits alone are read across spaces or "_" only in groups of 4, as in
    ACCOUNT_CANDIDATE: "0 12345" is a quantity and a ZIP code, not 012345.
    """
    whole = text[pieces[0][0]:pieces[-1][1]]
    if sum(ch.isalnum() for ch in whole) < min_digits or not any(ch.isdigit() for ch in whole):
        return False
    if not has_letters(whole) and len(pieces) > 1:
        joiners = {text[end] for _, end in pieces[:-1]}
        in_fours = (all(end - start == 4 for start, end in pieces[:-1])
                    and pieces[-1][1] - pieces[-1][0] <= 4)
        if joiners != {"-"} and ("-" in joiners or not in_fours):
            return False
    return is_known(whole)


# ---------------------------------------------------------------------------
# Numbers with no label
# ---------------------------------------------------------------------------

# ISO dates such as 2024-01-15, and dashed dates with the year last
# (01-15-2024). Never listed when unlabelled.
ISO_DATE = re.compile(r"(?<![^\W_]|-)(?:\d{4}-\d{2}-\d{2}|" + DASHED_DATE.pattern + r")(?![^\W_]|-)")


def find_review_numbers(text: str, *, taken: Iterable[Finding], exclude: Iterable[str],
                        min_digits: int) -> List[Finding]:
    """Long numbers nothing else was found for, for a person to check.

    text        the (normalised) text that was scrubbed
    taken       what was already found: replaced, or listed with a better reason
    exclude     exclude words from settings (phone, date, ...): a number
                right after one is not listed
    min_digits  shortest number listed (the same minimum as new accounts)

    What was taken is blanked out first, so a number that would run into it is
    still seen. Uses the account-number shape, so money, decimals and slash
    dates are never listed; phone numbers and ISO dates are skipped too.
    Returns findings of kind "review".
    """
    exclude = tuple(exclude)
    # What a number here must not touch, besides what was taken.
    off_limits = SpanLookup(
        Finding(m.start(), m.end(), "other", m.group(0))
        for pattern in (PHONE_SHAPE, ISO_DATE) for m in pattern.finditer(text))
    found = []
    for match in ACCOUNT_CANDIDATE.finditer(blank_out(text, taken)):
        start, end = match.start(), match.end()
        raw = match.group(0)
        digits = digits_only(raw)
        # A 9-digit number that could be a real SSN is a possible SSN; it is
        # listed even when min_digits is above 9, so it is never silently dropped.
        nine = bool(NINE_DIGITS.fullmatch(raw) and is_valid_ssn(digits))
        if len(digits) < min_digits and not nine:
            continue
        if off_limits.overlaps(start, end):
            continue
        if exclude and keyword_before(text, start, exclude, ACCOUNT_KEYWORD_WINDOW):
            continue
        _reason = ("nine_digits" if nine
                   else "unlabelled_letters" if _after_letters(text, start, exclude) else "unlabelled")
        found.append(Finding(start, end, "review", raw, reason=_reason))
    return found


def find_beside_lettered(text: str, *, covered: Iterable[Finding],
                         is_known: Callable[[str], bool], is_id: Callable[[str], bool],
                         min_digits: int, max_digits: int) -> List[Finding]:
    """Values with letters right after a number that was found or listed.

    text     the (normalised) text that was scrubbed
    covered  everything already replaced or listed in it, in any order
    The rest is as for find_lettered_accounts.

    In "Paid 66001122 11112222, EF7700113" only the first number is in the
    dictionary. find_lettered_accounts doesn't know that the second one gets
    listed, so the third would be neither replaced nor listed. Here a value
    counts when only a LIST_CONNECTOR stands between it and the nearest
    covered number before it. It then counts as covered itself, so the rest of
    a list is followed too. A date in the list is not returned but keeps it
    going, as in find_lettered_accounts.

    Returns findings of kind "review" with reason "beside".
    """
    spans = SpanLookup(covered)
    found = []
    chain_end = -1  # where the last value taken here ends; -1 for none yet
    for match in LETTERED_CANDIDATE.finditer(text):
        start, end, raw = match.start(), match.end(), match.group(0)
        if spans.overlaps(start, end):
            continue
        # Only the nearest number before it can be next to it. It is matched in
        # place: copying the text in between is slow when it is far away.
        before = spans.last_end(start)
        nearest = chain_end if before is None else max(before, chain_end)
        if nearest < 0 or LIST_CONNECTOR.fullmatch(text, nearest, start) is None:
            continue
        kind = _lettered_kind(raw, is_known, is_id, min_digits, max_digits)
        if kind in ("none", "other"):
            continue
        chain_end = end
        if kind != "date":
            found.append(Finding(start, end, "review", raw, reason="beside"))
    return found
