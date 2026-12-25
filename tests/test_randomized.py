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

import json
import os
import random
import re
from pathlib import Path

import openpyxl
import pytest

from scrubber.dictionary import AccountDictionary
from scrubber import ui
from scrubber.report import format_report, write_report_csv
from scrubber.run import run_scrub
from scrubber.scrub import TextScrubber
from tests.conftest import approve, write_dictionary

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


def _random_form(rng):
    """A number written in a random way: joined to others, words, signs and dashes."""
    number = rng.choice(["44332211", "0044332211", "4433 2211", "4433-2211", "4433\u00a02211", "AB7654321",
                         "ab-7654321", "AB 7654321", _digits(rng, 8), "CD" + _digits(rng, 7),
                         _digits(rng, 20), "212-34-5678", _valid_ssn_digits(rng)])
    other = rng.choice(["2026", "50", "1", "55667788", "closed", "USD", "Stmt", "x"])
    joiner = rng.choice([".", ",", "-", "\u2013", "\u2014", "_", " ", "", "$", "/", ", ", " - ",
                         ":", "(", ") ", "#", "|", "\u200b", " / "])
    labels = ["", "", "Account ", "SSN ", "Statement "]
    if number.isdigit() and rng.random() < .3:  # the same between its groups; found only with a label
        labels = ["Account "]
        joiner = joiner.replace("$", "-")  # a currency sign makes it amounts
        number = joiner.join([number[:3], number[3:5], number[5:]])
    form = rng.choice([number, number + joiner + other, other + joiner + number,
                       other + joiner + number + joiner + other, "$" + number + ".50"])
    return rng.choice(labels) + form


def _shows(number, text):
    """True if text holds the whole number, in any way of writing it.

    With a letter before or after it, one with letters is another code (CAB7654321).
    """
    digits = r"[^\w\n]?".join(map(re.escape, number.lstrip("0")))
    edge = r"[^\W_]" if number[0].isalpha() else r"\d"
    return re.search(rf"(?<!{edge}){digits}(?!{edge})", text, re.IGNORECASE) is not None


# Scenario: numbers written in random ways, each as a file name, a sheet name and
# a heading above other cells.
# Protects: whatever was listed or replaced, no dictionary number and no number on
# the list is readable in the printed report, the report CSV or the page's data.
# A failure means a report that people share, or the page, shows a full number.
@pytest.mark.parametrize("seed", range(8))
def test_no_full_number_in_any_report(make_settings, tmp_path, seed):
    rng = random.Random(seed)
    (tmp_path / "in").mkdir()
    for index in range(30):
        form = _random_form(rng)
        row = f'"{form}",SSN\n{_digits(rng, 8)},{_digits(rng, 7)}\n'
        (tmp_path / "in" / f"{re.sub(r'[/:|]', '-', form)} n{index}.csv").write_text(row, encoding="utf-8")
        workbook = openpyxl.Workbook()
        workbook.active.title = re.sub(r"[/:]", "-", form)[:31]
        workbook.active.append([form, "Note"])
        workbook.active.append([_digits(rng, 8), "x"])
        workbook.save(tmp_path / "in" / f"book {index}.xlsx")
    settings = make_settings(dictionary=write_dictionary(
        tmp_path / "known.xlsx", [("44332211", "ACCT1"), ("AB7654321", "ACCT2")]))
    result = run_scrub([tmp_path / "in"], settings)
    write_report_csv(tmp_path / "report.csv", result.reports, result.suspects, False)
    shown = {
        "screen": format_report(result.reports, header="", output_folder="out",
                                show_originals=False, suspects=result.suspects),
        "csv": (tmp_path / "report.csv").read_text(encoding="utf-8"),
        "page": json.dumps(ui.result_json(result, False, Path("out")), ensure_ascii=False)}
    numbers = {"44332211", "AB7654321", *(s.number for s in result.suspects)}
    assert len(numbers) > 40
    for where, text in shown.items():
        assert [n for n in sorted(numbers) if _shows(n, text)] == [], where
