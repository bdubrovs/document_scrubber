"""
WHAT IS UNDER TEST
    scrubber/safety.py: the post-save check every handler runs on its saved
    output (leftover_reason), and found_whole(), the fast search it uses.

HOW IT WORKS
    found_whole() replaced one regex search per replaced value, which took
    minutes on big spreadsheets. These tests compare it with that original
    search, written out here as reference_found(), on hand-picked edge
    cases and on thousands of seeded random texts, so the faster check is
    proven to give exactly the same answers. Every number is made up.
"""

from __future__ import annotations

import random
import re
import time

import pytest

from scrubber.detectors import account_key
from scrubber.safety import blanker, found_whole, leftover_reason
from scrubber.scrub import Replacement


def reference_found(text, values):
    """The plain way to check: one search per value, as a whole number.

    No digit may touch it, and no letter either when the value has letters.
    """
    def edge(value):
        return r"[^\W_]" if any(ch.isalpha() for ch in value) else r"\d"

    return {v for v in values
            if re.search(f"(?<!{edge(v)}){re.escape(v)}(?!{edge(v)})", text)}


def record(kind, original):
    """A Replacement as the scrubber records one (only kind and original matter here)."""
    return Replacement(location="cell A1", kind=kind, original=original,
                       replacement="X")


# Scenario: values at the edges of what counts as "a whole number".
# Protects: found_whole agrees with the original search on overlaps
# ("34-56" inside "12-34-56"), digits touching either side, letters
# touching either side, spaces inside numbers and repeated values.
# A failure means the faster check misses a leftover the old one caught
# (unsafe output saved) or flags one it didn't (good files refused).
@pytest.mark.parametrize("text, values", [
    ("12-34-56", ["34-56", "12-34", "12-34-56"]),
    ("912345678 and 12345678", ["12345678"]),
    ("912345678", ["12345678"]),
    ("ACC12345678x", ["12345678"]),
    ("1234 5678 9012", ["1234 5678", "5678 9012", "1234 5678 9012"]),
    ("078-05-1120", ["078-05-1120", "078051120"]),
    ("a-123-45-6789-b", ["123-45-6789"]),
    ("123-45-67890", ["123-45-6789"]),
    ("", ["12345678"]),
    ("\uff11\uff12\uff13\uff14\uff15\uff16\uff17\uff18 9", ["\uff11\uff12\uff13\uff14\uff15\uff16\uff17\uff18"]),
    ("\uff1112345678", ["12345678"]),  # a full-width digit touching it
    ("12345678", []),
])
def test_found_whole_edge_cases(text, values):
    assert found_whole(text, values) == reference_found(text, values)


# Scenario: thousands of random texts mixing digits, separators and
# letters, with values drawn from them and made up.
# Protects: the faster check gives exactly the original answers.
# A failure means the two disagree; the seed in the message reproduces it.
def test_found_whole_matches_original_search_randomly():
    alphabet = "0123456789" * 3 + "- -ab,\n"
    for seed in range(3000):
        rng = random.Random(seed)
        text = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 60)))
        values = set()
        for _ in range(rng.randint(0, 6)):
            if text and rng.random() < 0.7:
                start = rng.randrange(len(text))
                values.add(text[start:start + rng.randint(1, 12)])
            else:
                values.add("".join(rng.choice("0123456789-") for _ in range(rng.randint(1, 10))))
        values = {v for v in values if v}
        assert found_whole(text, values) == reference_found(text, values), f"seed {seed}"


# Scenario: a big spreadsheet's worth of replaced values and text.
# Protects: the check stays fast (it took over a minute for 10,000 values
# before found_whole), so big files don't seem to hang.
# A failure means the check is back to one search per value.
def test_found_whole_is_fast_on_big_inputs():
    rng = random.Random(1)
    values = {str(rng.randint(10**9, 10**10)) for _ in range(10000)}
    text = " ".join(f"ACC{n:05d}" for n in range(50000))
    started = time.perf_counter()
    assert found_whole(text, values) == set()
    assert time.perf_counter() - started < 10


# Scenario: the full check on clean and unsafe text.
# Protects: leftovers are reported by kind without the value; short known
# accounts are not checked; SSN shapes are always checked; the reason
# names the first leftover in the order values were replaced.
# A failure means unsafe output could be saved or the reason leaks a value.
def test_leftover_reason():
    replaced = [record("account", "87654321"), record("ssn", "078-05-1120"),
                record("account", "12345")]
    assert leftover_reason(["ACCT4 XXX-XX-XXXX ZIP 12345"], replaced, 6) is None
    assert leftover_reason(["still 87654321"], replaced, 6) == "a replaced account value is still readable"
    assert leftover_reason(["078-05-1120 87654321"], replaced, 6) == \
        "a replaced account value is still readable"
    assert leftover_reason(["078\u201105\u20111120"], replaced, 6) == "a replaced ssn value is still readable"
    # A dash that is punctuation hides nothing: these were never replaced.
    for text in ("212-34-5678\u2014on file", "212-34-5678- x", ": -212-34-5678", "212\u201334\u20135678\u2013"):
        assert leftover_reason([text], replaced, 6) == "an SSN is still readable", text
    assert leftover_reason(["new 219-09-9999"], replaced, 6) == "an SSN is still readable"


# Scenario: the same account number written with and without leading zeros,
# dashes, spaces or full-width digits.
# Protects: every account comparison sees these as one number.
# A failure means 000123456 and 123456 are treated as different accounts.
@pytest.mark.parametrize("text, key", [
    ("000123456", "123456"), ("123456", "123456"), ("000-123456", "123456"),
    ("0000 1234 56", "123456"), ("\uff10\uff10\uff11\uff12\uff13", "123"), ("000", "0"),
])
def test_account_key(text, key):
    assert account_key(text) == key


# Scenario: an account replaced as written in one format, still present in
# the output in another (more or fewer leading zeros, dashes).
# Protects: the post-save check compares accounts ignoring leading zeros,
# whichever side has them, and wherever the number sits (glued to letters
# too, like the exact-match check).
# A failure means "123456" ships after "000123456" was replaced.
@pytest.mark.parametrize("original", ["000123456", "123456", "0000-123456"])
@pytest.mark.parametrize("left", [
    "ref 123456", "ref 000123456", "ref 0000000123456", "ref 000-123456",
    "ref 0001-23456", "ref 123-456", "REF0123456", "a\n00123456\nb",
])
def test_leftover_with_other_leading_zeros(original, left):
    replaced = [record("account", original)]
    assert leftover_reason([left], replaced, 6) == "a replaced account value is still readable"


# Scenario: text near a replaced zero-padded account that is NOT that
# account: a short form (a ZIP code), a longer different number, the same
# digits inside a longer number, and an SSN-kind record. (Dashes are not
# a difference: 123-456 is 123456, as in the dictionary.)
# Protects: ignoring leading zeros doesn't refuse good files.
# A failure means clean output is deleted as unsafe.
@pytest.mark.parametrize("text", [
    "ZIP 12345", "ref 1234560", "ref 91234560", "ACCT4 ******456",
])
def test_no_leftover_for_other_numbers(text):
    replaced = [record("account", "000012345"), record("account", "000123456"),
                record("ssn", "078-05-1120")]
    assert leftover_reason([text], replaced, 6) is None
    # An SSN replacement is never compared ignoring zeros.
    assert leftover_reason(["ref 78051120"], [record("ssn", "078051120")], 6) is None


# Scenario: a replaced plain 9-digit SSN still in the output, and one written
# with dashes.
# Protects: the first message explains that the same digits stand somewhere
# without an SSN label; no message holds a number.
# A failure means the owner can't find out why the file is refused.
def test_ssn_copy_message():
    plain = leftover_reason(["ref 212345678"], [record("ssn", "212345678")], 6)
    assert plain == ("a replaced ssn value is still readable "
                     "(the same 9 digits also appear without an SSN label)")
    dashed = leftover_reason(["ref 212-34-5678"], [record("ssn", "212-34-5678")], 6)
    assert dashed == "a replaced ssn value is still readable"


# Scenario: thousands of replaced accounts and a long text, checked
# ignoring leading zeros.
# Protects: the extra comparison stays a few passes over the text.
# A failure means big files seem to hang after scrubbing.
def test_leading_zero_check_is_fast():
    replaced = [record("account", f"000{10000000 + n}") for n in range(20000)]
    text = " ".join(f"note {20000000 + n}" for n in range(50000))
    started = time.perf_counter()
    assert leftover_reason([text], replaced, 6) is None
    assert time.perf_counter() - started < 10


# Scenario: a replaced account that is also part of a longer number the
# scrubber left on purpose, and the same account left anywhere else.
# Protects: a file isn't refused for a number that is listed for the user, but
# a real miss still stops it, also inside another number; SSNs always do.
# A failure means files that can't be scrubbed at all, or a miss getting through.
def test_numbers_left_on_purpose():
    replaced = [record("account", "44332211"), record("ssn", "212345678")]
    blank = blanker(["44332211-2026", "4433 2211 5566 7788", "44332211-2026-7", "$44332211"])
    for text in ("ref 44332211-2026.", "44332211\u20112026", "card 4433 2211 5566 7788"):
        assert leftover_reason([text], replaced, 6, [blank(text)]) is None, text
    assert leftover_reason(["ref 44332211-2026."], replaced, 6) is not None  # not listed: a miss
    for text in ("44332211", "44332211-20267", "x44332211-2026", "44332211-2026 44332211"):
        assert leftover_reason([text], replaced, 6, [blank(text)]) == \
            "a replaced account value is still readable", text
    assert "ssn" in leftover_reason(["212345678-1"], replaced, 6, ["\0" * 11])
    # The longest one wins, and the text keeps its length.
    assert blank("x 44332211-2026-7, $44332211.") == f"x {chr(0) * 15}, {chr(0) * 9}."
    assert blanker([])("44332211-2026") == "44332211-2026"


# Scenario: leftover_reason with a confirmed SSN that is still present in
# one of the output strings, even though no replaced-value record names it.
# Protects: a confirmed SSN isn't silently skipped when no other rule caught
# it; every string is checked individually so digits across two strings don't
# form a false positive.
# A failure means a confirmed SSN is left readable in the saved file.
def test_confirmed_ssn_left_over():
    confirmed = frozenset({"078051120"})
    replaced = []

    # Still present in one string: must be detected.
    assert leftover_reason(["SSN 078-05-1120"], replaced, 6,
                           confirmed_ssns=confirmed) is not None

    # Digits split across two strings: not a miss (never joined).
    assert leftover_reason(["07805", "1120"], replaced, 6,
                           confirmed_ssns=confirmed) is None

    # Already replaced (XXX-XX-XXXX has no matching digit group): clean.
    assert leftover_reason(["SSN XXX-XX-XXXX"], replaced, 6,
                           confirmed_ssns=confirmed) is None

    # Empty confirmed set: no extra check; bare digits are not SSN-shaped.
    assert leftover_reason(["078051120"], replaced, 6,
                           confirmed_ssns=frozenset()) is None
