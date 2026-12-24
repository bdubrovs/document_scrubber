"""
WHAT IS UNDER TEST
    TextScrubber on randomly generated text: every planted SSN and account
    number must be removed, new accounts once they are approved, and every
    look-alike distractor (phones, dates, ZIP codes, money, order numbers)
    must survive exactly.

HOW IT WORKS
    Each case is built from random.Random(seed), so it is fully reproducible.
    A failing case prints its seed; re-run just that case with
        SCRUBBER_SEED=<seed> python -m pytest tests/test_randomized.py
    The default run checks CASES seeds. No extra library is used.
"""

from __future__ import annotations

import os
import random
import re

import pytest

from scrubber.dictionary import AccountDictionary
from scrubber.scrub import TextScrubber
from tests.conftest import approve

CASES = 300
KNOWN = ["000012345", "000023456", "000034567"]  # the sample dictionary


def _valid_ssn_digits(rng):
    area = rng.choice([a for a in range(1, 900) if a != 666])
    return f"{area:03d}{rng.randint(1, 99):02d}{rng.randint(1, 9999):04d}"


def _digits(rng, length):
    return str(rng.randint(1, 9)) + "".join(str(rng.randint(0, 9)) for _ in range(length - 1))


def build_case(seed):
    """Return (text, planted originals, distractors that must survive)."""
    rng = random.Random(seed)
    planted, keep, parts = [], [], []
    used = set()

    def fresh(length):
        # Distinct numbers, none equal to a dictionary entry.
        while True:
            value = _digits(rng, length)
            if value not in used and value.lstrip("0") not in {k.lstrip("0") for k in KNOWN}:
                used.add(value)
                return value

    for _ in range(rng.randint(3, 10)):
        kind = rng.choice(["ssn_dash", "ssn_space", "ssn_bare", "acct_new", "acct_known",
                           "phone", "date", "slash_date", "zip", "money", "order", "words"])
        if kind == "ssn_dash":
            d = _valid_ssn_digits(rng)
            value = f"{d[:3]}-{d[3:5]}-{d[5:]}"
            planted.append(value)
            parts.append(f"Ref {value}")
        elif kind == "ssn_space":
            d = _valid_ssn_digits(rng)
            value = f"{d[:3]} {d[3:5]} {d[5:]}"
            planted.append(value)
            parts.append(f"Ref {value}")
        elif kind == "ssn_bare":
            value = _valid_ssn_digits(rng)
            planted.append(value)
            parts.append(f"{rng.choice(['SSN', 'Social Security No', 'ss#'])}: {value}")
        elif kind == "acct_new":
            value = fresh(rng.randint(6, 17))
            planted.append(value)
            parts.append(f"{rng.choice(['Account', 'Acct #', 'A/C', 'Routing'])} {value}")
        elif kind == "acct_known":
            value = rng.choice(KNOWN)
            planted.append(value)
            parts.append(f"Reference {value}")
        elif kind == "phone":
            value = rng.choice([f"555-{rng.randint(100, 999)}-{rng.randint(1000, 9999)}",
                                f"(555) {rng.randint(100, 999)}-{rng.randint(1000, 9999)}"])
            keep.append(value)
            parts.append(f"Call {value}")
        elif kind == "date":
            value = f"20{rng.randint(10, 29)}-{rng.randint(1, 12):02d}-{rng.randint(1, 28):02d}"
            keep.append(value)
            parts.append(f"Opened {value}")
        elif kind == "slash_date":
            value = f"{rng.randint(1, 12):02d}/{rng.randint(1, 28):02d}/20{rng.randint(10, 29)}"
            keep.append(value)
            parts.append(f"Due {value}")
        elif kind == "zip":
            value = f"{fresh(5)}-{rng.randint(1000, 9999)}"
            keep.append(value)
            parts.append(f"Mail to {value}")
        elif kind == "money":
            value = rng.choice([f"${rng.randint(1, 999)},{rng.randint(100, 999)}.{rng.randint(10, 99)}",
                                f"${fresh(8)}"])
            keep.append(value)
            parts.append(f"Paid {value}")
        elif kind == "order":
            value = fresh(rng.randint(6, 12))
            keep.append(value)
            parts.append(f"Order {value}")
        else:
            parts.append(rng.choice(["Thank you", "See attached", "Regards", "No changes"]))
    return ". ".join(parts) + ".", planted, keep


def _seeds():
    if os.environ.get("SCRUBBER_SEED"):
        return [int(os.environ["SCRUBBER_SEED"])]
    return range(CASES)


@pytest.fixture
def scrubber(make_settings, dictionary_path):
    return TextScrubber(make_settings(), AccountDictionary.load(dictionary_path))


def _present(value, text):
    """True if value appears in text as a whole number (not inside a longer one)."""
    return re.search(r"(?<![\d])" + re.escape(value) + r"(?![\d])", text) is not None


# Scenario: random mixes of planted values and look-alike distractors.
# Protects: recall (every new account listed as likely, every planted value
# removed once those are approved) and precision (nothing else is listed as
# likely, every distractor kept exactly), plus idempotence on the result.
# A failure means some realistic combination leaks data or damages text;
# the message gives the seed to reproduce it.
@pytest.mark.parametrize("seed", _seeds())
def test_random_case(scrubber, seed):
    text, planted, keep = build_case(seed)
    scrubber.scrub(text, "x")
    approved = approve(scrubber)
    assert set(approved) <= set(planted), f"seed {seed}: {approved} listed, planted {planted}"
    out, records = scrubber.scrub(text, "x")
    for value in planted:
        assert not _present(value, out), f"seed {seed}: planted {value!r} survived in {out!r}"
    for value in keep:
        assert value in out, f"seed {seed}: distractor {value!r} was changed in {out!r}"
    assert len(records) == len(planted), f"seed {seed}: {len(records)} changes for {len(planted)} planted"
    assert scrubber.scrub(out, "x")[1] == [], f"seed {seed}: output not stable"
