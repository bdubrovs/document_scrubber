"""
WHAT IS UNDER TEST
    SSN detection in scrubber/detectors.py: find_ssns, is_valid_ssn,
    digits_only, keyword_before, find_confirmed_ssns and ssn_to_confirm.

HOW IT WORKS
    Pure functions on strings; no files. Every number is made up.
"""

from __future__ import annotations

import pytest

from scrubber.detectors import (
    digits_only,
    find_confirmed_ssns,
    find_ssns,
    is_valid_ssn,
    ssn_to_confirm,
)

KEYWORDS = ("ssn", "social security", "ss#", "ss no")


def found(text, column_is_ssn=False):
    """Return just the matched strings, for short assertions."""
    return [f.text for f in find_ssns(text, KEYWORDS, column_is_ssn)]


# Scenario: formatted SSNs in many positions and punctuation.
# Protects: the shape alone is enough; position in the text doesn't matter.
# A failure means some SSNs in documents are left in place.
@pytest.mark.parametrize("text, expected", [
    ("078-05-1120", ["078-05-1120"]),
    ("078 05 1120", ["078 05 1120"]),
    ("SSN: 123-45-6789.", ["123-45-6789"]),
    ("(123-45-6789)", ["123-45-6789"]),
    ("a 123-45-6789 b 234-56-7890 c", ["123-45-6789", "234-56-7890"]),
    ("line1\n123-45-6789\nline3", ["123-45-6789"]),
    ("\"123-45-6789\",x", ["123-45-6789"]),
])
def test_formatted_ssns_found(text, expected):
    assert found(text) == expected


# Scenario: numbers that look similar but are not SSNs.
# Protects: phones, dates, ZIP+4, invalid SSNs and embedded codes are left
# alone.
# A failure means the scrubber destroys ordinary data (false positives).
@pytest.mark.parametrize("text", [
    "555-123-4567",          # phone
    "(555) 123-4567",        # phone
    "2024-01-15",            # date
    "12345-6789",            # ZIP+4
    "123-45-678",            # too short
    "123-45-67890",          # too long
    "123-45 6789",           # mixed separators
    "000-12-3456",           # area 000
    "666-12-3456",           # area 666
    "912-34-5678",           # area 9xx
    "123-00-4567",           # group 00
    "123-45-0000",           # serial 0000
    "ID-123-45-6789",        # part of a code
    "ABC123-45-6789",        # glued to letters
    "123456789",             # 9 digits but no keyword
    "ABC123456789",          # glued to letters
])
def test_not_ssns(text):
    assert found(text) == []


# Scenario: SSNs joined to other words with underscores.
# Protects: "_" doesn't hide a clear SSN, in a text as in a file name; it
# never joins groups of digits into one.
# A failure means "form_123-45-6789" keeps the SSN readable without a word.
def test_ssns_beside_underscores():
    assert found("form_123-45-6789_final") == ["123-45-6789"]
    assert found("SSN_123456789") == ["123456789"]
    assert found("form_123456789") == [] and found("123_45_6789") == []


# Scenario: plain 9-digit numbers with an SSN keyword before them.
# Protects: unformatted SSNs are caught when labelled, in any case.
# A failure means "SSN: 123456789" stays in the document.
@pytest.mark.parametrize("text", [
    "SSN: 123456789",
    "ssn 123456789",
    "Social Security Number: 123456789",
    "SS# 123456789",
    "ss no. 123456789",
])
def test_bare_nine_digits_with_keyword(text):
    assert found(text) == ["123456789"]


# Scenario: keyword too far away, inside another word, or separated by
# another number.
# Protects: a keyword only marks the number right after it.
# A failure means unrelated 9-digit numbers get scrubbed as SSNs.
@pytest.mark.parametrize("text", [
    "SSN" + " " * 40 + "123456789",                   # beyond the window
    "classnames 123456789",                          # "ssn" inside a word
    "SSN 078-05-1120 then order 123456789",          # digits in between
    "SSN: 912345678",                                # invalid SSN
    "SSN: XXX-XX-XXXX. Order 123456789",             # sentence break
    "SSN not on file for this one 123456789",        # too many words
])
def test_bare_nine_digits_not_tied_to_keyword(text):
    assert "123456789" not in found(text) and "912345678" not in found(text)


# Scenario: a cell under an "SSN" column header.
# Protects: spreadsheet columns of plain SSNs are caught without a keyword.
# A failure means whole SSN columns in Excel/CSV survive scrubbing.
def test_column_hint_marks_plain_numbers():
    assert found("123456789", column_is_ssn=True) == ["123456789"]
    assert found("912345678", column_is_ssn=True) == []


# Scenario: findings returned with correct positions, in order.
# Protects: the replacer can splice by position.
# A failure means replacements land in the wrong place.
def test_positions_are_exact_and_ordered():
    text = "SSN 123456789 and 234-56-7890"
    findings = find_ssns(text, KEYWORDS)
    assert [text[f.start:f.end] for f in findings] == ["123456789", "234-56-7890"]
    assert all(f.kind == "ssn" for f in findings)


# Scenario: SSN validity rules directly.
# Protects: is_valid_ssn applies all SSA rules and needs exactly 9 digits.
# A failure means invalid numbers are treated as SSNs or valid ones dropped.
@pytest.mark.parametrize("digits, valid", [
    ("078051120", True), ("899999999", True), ("000123456", False),
    ("666123456", False), ("900123456", False), ("123004567", False),
    ("123450000", False), ("12345678", False), ("1234567890", False),
])
def test_is_valid_ssn(digits, valid):
    assert is_valid_ssn(digits) is valid


# Scenario: digits from other scripts and non-decimal digit symbols.
# Protects: full-width digits compare like ASCII; superscripts are dropped.
# A failure means look-alike digits slip past matching.
def test_digits_only_normalises():
    assert digits_only("０７８-05-1120") == "078051120"
    assert digits_only("12²3") == "123"
    assert find_ssns("０７８-０５-１１２０", KEYWORDS)[0].text == "０７８-０５-１１２０"


# --- find_confirmed_ssns ---

# Scenario: a confirmed SSN written in many different layouts.
# Protects: the scrubber replaces the number however it appears in the
# document, so no layout slips through after a person approved it.
# A failure means an approved SSN is left readable in some file types.
@pytest.mark.parametrize("text, confirmed, expected_text", [
    # Plain 9 digits.
    ("234567890", "234567890", "234567890"),
    # Dashed layout.
    ("234-56-7890", "234567890", "234-56-7890"),
    # Spaced layout.
    ("234 56 7890", "234567890", "234 56 7890"),
    # Dot-separated layout.
    ("234.56.7890", "234567890", "234.56.7890"),
    # Mixed break: five digits then dash then four.
    ("23456-7890", "234567890", "23456-7890"),
    # Non-breaking hyphen (U+2011) is normalised to a plain dash first.
    ("234\u201156\u20117890", "234567890", "234\u201156\u20117890"),
    # Digit by digit with spaces.
    ("2 3 4 5 6 7 8 9 0", "234567890", "2 3 4 5 6 7 8 9 0"),
    # SSN followed by an extra group: match stops at 9 digits.
    ("234567890-01", "234567890", "234567890"),
    # SSN inside a code (letters before it are not digits so they don't block).
    ("ID-234-56-7890", "234567890", "234-56-7890"),
    # SSN with letters glued on (the digits are found inside the token).
    ("AB234567890", "234567890", "234567890"),
    # 8-digit version of an SSN with a leading zero (zfill makes it 9).
    ("78051120", "078051120", "78051120"),
])
def test_confirmed_ssn_forms(text, confirmed, expected_text):
    findings = find_confirmed_ssns(text, {confirmed})
    assert findings, f"expected a match in {text!r} for confirmed {confirmed!r}"
    assert findings[0].text == expected_text
    assert findings[0].kind == "ssn"


# Scenario: texts that must NOT be matched with the given confirmed set.
# Protects: a confirmed SSN does not replace digits that happen to share a
# few of its characters but are a different number.
# A failure means unrelated numbers are destroyed.
@pytest.mark.parametrize("text, confirmed", [
    # 10 digits: too long even with the confirmed number inside.
    ("1234567890", "234567890"),
    # Different 9 digits: not in the confirmed set.
    ("2345678901", "234567890"),
    # A phone number: 10 digits in all, so never the 9 confirmed ones.
    ("234-567-8901", "234567890"),
    # Digits split across a line break: gaps never cross line boundaries.
    ("23456\n7890", "234567890"),
    # Empty confirmed set: nothing is ever matched.
    ("234567890", ""),
])
def test_confirmed_ssn_leaves_others(text, confirmed):
    confirmed_set = {confirmed} if confirmed else set()
    assert find_confirmed_ssns(text, confirmed_set) == []


# --- ssn_to_confirm ---

# Scenario: ssn_to_confirm infers the right 9-digit value from a sighting.
# Protects: the confirm choice offered to the user is the one the scrubber
# will actually replace, in every layout a sighting can have.
# A failure means the user confirms something the scrubber won't find, or
# a code with letters is offered as an SSN without a label.
@pytest.mark.parametrize("written, labelled, expected", [
    # Valid 9 digits (no label needed).
    ("123456789", False, "123456789"),
    ("123456789", True, "123456789"),
    # Invalid SSN area (9xx) without a label: rejected.
    ("912345678", False, ""),
    # Invalid SSN but labelled: accepted (the label means a person said so).
    ("912345678", True, "912345678"),
    # 7 digits labelled: pad to 9 (leading zeros were lost).
    ("1234567", True, "001234567"),
    # 8 digits labelled: pad to 9.
    ("12345678", True, "012345678"),
    # SSN inside a longer number with letters, labelled: extracted.
    ("ID-234-56-7890", True, "234567890"),
    # One SSN with more digits after it: the SSN alone is offered.
    ("234-56-7890-01", False, "234567890"),
    ("234567890-01", True, "234567890"),
    # Two distinct SSNs inside the text: ambiguous, return "".
    ("123-45-6789 234-56-7890", True, ""),
    # 10 digits: no SSN shape matches, return "".
    ("1234567890", True, ""),
    # Letters and no label: reject (may be a code, not a lost-zero SSN).
    ("AB234567890", False, ""),
])
def test_ssn_to_confirm(written, labelled, expected):
    assert ssn_to_confirm(written, labelled) == expected
