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

from scrubber.safety import found_whole, leftover_reason
from scrubber.scrub import Replacement


def reference_found(text, values):
    """The original check: one search per value, as a whole number."""
    return {v for v in values if re.search(r"(?<!\d)" + re.escape(v) + r"(?!\d)", text)}


def record(kind, original):
    """A Replacement as the scrubber records one (only kind and original matter here)."""
    return Replacement(location="cell A1", kind=kind, original=original,
                       replacement="X", new_id=False)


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
    assert leftover_reason(["ACCT0004 XXX-XX-XXXX ZIP 12345"], replaced, 6) is None
    assert leftover_reason(["still 87654321"], replaced, 6) == "a replaced account value is still readable"
    assert leftover_reason(["078-05-1120 87654321"], replaced, 6) == \
        "a replaced account value is still readable"
    assert leftover_reason(["078\u201105\u20111120"], replaced, 6) == "a replaced ssn value is still readable"
    assert leftover_reason(["new 219-09-9999"], replaced, 6) == "an SSN is still readable"
