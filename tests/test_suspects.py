"""
WHAT IS UNDER TEST
    scrubber/suspects.py: collect_suspects, better_reason, in_group,
    suspects_path, and the REASON_TEXT dictionary.

HOW IT WORKS
    Pure functions on made-up numbers and strings. No files, no dictionary.
    Every account number is made up.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from scrubber.suspects import (
    GROUPS,
    MAX_PLACES,
    REASON_TEXT,
    REASONS,
    Sighting,
    Suspect,
    better_reason,
    collect_suspects,
    in_group,
    suspects_path,
)


def _sightings(*triples):
    """Build a list of Sighting from (original, location, reason) tuples."""
    return [Sighting(original=o, location=l, reason=r) for o, l, r in triples]


def _run(file_sightings):
    """Call collect_suspects with a list of (file_name, Sighting list)."""
    return collect_suspects(file_sightings)


# Scenario: the same number written three ways in two files (with leading
# zeros, without, and with a dash) gives one entry.
# Protects: variants of the same account are never double-counted or listed
# separately; the longest form with its leading zeros is kept.
# A failure means the same account appears two or three times in the list,
# confusing the user about how many numbers need approval.
def test_one_entry_per_number():
    sightings_a = _sightings(
        ("0087654321", "row 1", "column"),
        ("87654321",   "row 2", "column"),
    )
    sightings_b = _sightings(
        ("8765-4321",  "row 3", "list"),
    )
    result = _run([("file_a.csv", sightings_a), ("file_b.csv", sightings_b)])
    assert len(result) == 1
    s = result[0]
    # Longest account_chars form is "0087654321".
    assert s.number == "0087654321"
    assert s.count == 3


# Scenario: the same number seen first with reason "unlabelled", then with
# reason "column" in another file.
# Protects: the best (earlier in REASONS) reason is kept and determines the
# group, so a number labelled anywhere is shown as "likely", not "unsure".
# A failure means a labelled account number lands in the unsure group and the
# user is not warned that it is a likely account.
def test_best_reason_wins():
    result = _run([
        ("a.csv", _sightings(("87654321", "row 1", "unlabelled"))),
        ("b.csv", _sightings(("87654321", "row 1", "column"))),
    ])
    assert len(result) == 1
    assert result[0].reason == "column"
    assert result[0].group == "likely"


# Scenario: a mix of reasons from all three groups.
# Protects: the output is sorted likely → possible_ssn → unsure; within
# unsure, beside comes before unlabelled; within likely, first-seen order
# is preserved.
# A failure means the page shows possible SSNs before likely accounts, or
# unsure numbers before possible SSNs, making the most important findings
# hard to see.
def test_order():
    result = _run([("f.csv", _sightings(
        ("99887766", "row 1", "unlabelled"),   # unsure, seen first
        ("77665544", "row 2", "nine_digits"),  # possible_ssn
        ("55443322", "row 3", "column"),       # likely, first seen
        ("33221100", "row 4", "column"),       # likely, second seen
        ("11009988", "row 5", "beside"),       # unsure, beside
    ))])
    groups = [s.group for s in result]
    # All likely before all possible_ssn before all unsure.
    assert groups == ["likely", "likely", "possible_ssn", "unsure", "unsure"]
    # Within likely, first-seen order: 55443322 before 33221100.
    likely = [s for s in result if s.group == "likely"]
    assert likely[0].number == "55443322"
    assert likely[1].number == "33221100"
    # Within unsure, beside comes before unlabelled, as in REASONS.
    unsure = [s for s in result if s.group == "unsure"]
    assert unsure[0].reason == "beside"
    assert unsure[1].reason == "unlabelled"


# Scenario: 5,000 likely numbers are all returned.
# Protects: the list is never truncated for likely accounts, so not a single
# likely account is silently dropped from the output.
# A failure means the user thinks they have approved all accounts but some
# are still readable in the scrubbed files.
def test_likely_never_cut():
    sightings = _sightings(
        *[(str(10000000 + i), f"row {i}", "column") for i in range(5000)]
    )
    result = _run([("big.csv", sightings)])
    assert len(result) == 5000


# Scenario: more than MAX_PLACES sightings for one number.
# Protects: places is capped so reports don't grow unbounded, but count
# still reflects the true number of occurrences so the user knows.
# A failure means the report implies a number appeared fewer times than it
# did, or the list keeps every location and becomes unreadable.
def test_places_capped_but_counted():
    sightings = _sightings(
        *[("87654321", f"row {i}", "column") for i in range(30)]
    )
    result = _run([("f.csv", sightings)])
    assert len(result) == 1
    s = result[0]
    assert len(s.places) == MAX_PLACES
    assert s.count == 30


# Scenario: every reason code has a human-readable text entry.
# Protects: the report never shows an empty string where a reason description
# should be, because a reason was added to REASONS but not to REASON_TEXT.
# A failure means the page or report shows a blank "why" for some suspects.
def test_every_reason_has_text():
    for reason in REASONS:
        assert reason in REASON_TEXT, f"REASON_TEXT missing entry for {reason!r}"
        assert REASON_TEXT[reason]


# Scenario: in_group filters to the given group.
# Protects: the report can ask for just the likely accounts or just the
# possible SSNs without iterating itself.
# A failure means the page shows all suspects in one undifferentiated list.
def test_in_group():
    suspects = [
        Suspect(key="1", number="11112222", reason="column", places=[]),
        Suspect(key="2", number="22223333", reason="nine_digits", places=[]),
        Suspect(key="3", number="33334444", reason="unlabelled", places=[]),
    ]
    assert [s.number for s in in_group(suspects, "likely")] == ["11112222"]
    assert [s.number for s in in_group(suspects, "possible_ssn")] == ["22223333"]
    assert [s.number for s in in_group(suspects, "unsure")] == ["33334444"]
    assert in_group(suspects, "nope") == []


# Scenario: the Excel list for an .xlsx and an .xlsm dictionary.
# Protects: the list is never created in the output folder (which may be
# shared), only next to the dictionary, and is always an .xlsx.
# A failure means the Excel list appears where other people might read it, or
# Excel refuses to open it.
def test_suspects_path():
    assert suspects_path(Path("data/accounts.xlsx")) == Path("data/accounts.suspected.xlsx")
    assert suspects_path(Path("/home/user/my_dict.xlsx")) == Path("/home/user/my_dict.suspected.xlsx")
    assert suspects_path(Path("data/accounts.xlsm")) == Path("data/accounts.suspected.xlsx")


# Scenario: better_reason picks the earlier entry in REASONS.
# Protects: a number seen as "unlabelled" but also as "column" is grouped as
# likely, not unsure.
# A failure means the worst reason wins and the group is wrong.
def test_better_reason():
    assert better_reason("column", "unlabelled") == "column"
    assert better_reason("unlabelled", "column") == "column"
    assert better_reason("list", "label") == "label"
    assert better_reason("beside", "nine_digits") == "nine_digits"
    # Same reason: returns the same string.
    assert better_reason("list", "list") == "list"
