"""
WHAT IS UNDER TEST
    scrubber/suspects.py: collect_suspects, better_reason, in_group,
    suspects_path, the REASON_TEXT dictionary, and Suspect.can_be_account.

HOW IT WORKS
    Pure-function tests use made-up numbers and strings with no files.
    test_what_can_be_approved goes through a real run_scrub so the reasons
    and suggested IDs come from the same detection rules the page uses.
    Every account number and SSN is made up.
"""

from __future__ import annotations

from dataclasses import fields
from pathlib import Path

import pytest

from scrubber.run import run_scrub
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
from tests.conftest import write_dictionary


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


# Scenario: Suspect.ssn is excluded from repr so it cannot appear in error
# messages, debug output or logs.
# Protects: a full SSN is never shown to anyone or written to disk through
# an inadvertent str(suspect) call.
# A failure means a full SSN appears in an error message or test output.
def test_ssn_not_in_repr():
    # key and number are made-up, different from the SSN value so the repr
    # check is meaningful (key and number do appear in repr).
    s = Suspect(key="99887766", number="99887766", reason="nine_digits",
                ssn="234567890")
    # repr must not contain the SSN value.
    assert "234567890" not in repr(s), repr(s)
    # key and number do appear, confirming repr is functional.
    assert "99887766" in repr(s)
    # The field itself is excluded from repr.
    ssn_field = next(f for f in fields(Suspect) if f.name == "ssn")
    assert not ssn_field.repr


# Scenario: can_be_account is True for a number with a suggested ID or with
# reason nine_digits; False for every other reason in NO_ID_REASONS.
# Protects: the page shows an Approve button only for numbers that can be
# added to the dictionary as they stand.
# A failure means a button is shown for a number whose format can't be added,
# or hidden for a plain 9-digit number whose status isn't known.
def test_can_be_account():
    def make(reason, suggested_id=""):
        return Suspect(key="x", number="12345678", reason=reason,
                       suggested_id=suggested_id)

    # A suggested ID: always approvable.
    assert make("label", "ACCT1").can_be_account is True
    assert make("column", "ACCT2").can_be_account is True
    # nine_digits: approvable even without an ID.
    assert make("nine_digits").can_be_account is True
    # Every other NO_ID_REASONS code: not approvable.
    for reason in ("contains", "after_letters", "unclear",
                   "ssn_elsewhere", "ssn_inside", "ssn_label",
                   "unlabelled_letters"):
        assert make(reason).can_be_account is False, f"reason={reason!r}"
    # An unsure number without a suggested ID: not approvable.
    assert make("unlabelled").can_be_account is False


# Scenario: every row of the spec table, through a real run_scrub.
# Protects: can_be_account and ssn use the same reasons and IDs the page
# and report will see, so the buttons and approvals will work correctly.
# A failure means the page would show the wrong buttons, or approving a
# number as an SSN would not replace it.
def test_what_can_be_approved(tmp_path, make_settings):
    # Dictionary holds the two accounts needed for specific test cases.
    # 44332211 is used to test "longer number holding a dictionary account".
    # Every number is made up.
    dict_path = write_dictionary(tmp_path / "accounts.xlsx",
                                 [("44332211", "ACCT1")])
    settings = make_settings(dictionary=dict_path)

    def run_one(text: str):
        """Scrub one CSV cell; return all resulting suspects."""
        f = tmp_path / "input.csv"
        f.write_text(text, encoding="utf-8")
        return run_scrub([f], settings).suspects

    # -----------------------------------------------------------
    # Rows 1-7 of the spec table.  Each is a separate run so the
    # suggested IDs start from ACCT2 each time (ACCT1 is taken).
    # -----------------------------------------------------------

    # Row 1: "Account 44556677" — an 8-digit account; a person can still say it is an SSN.
    suspects = run_one("Account 44556677")
    assert len(suspects) == 1, suspects
    s = suspects[0]
    assert s.can_be_account, f"Account flag wrong: reason={s.reason!r}, suggested_id={s.suggested_id!r}"
    assert s.ssn == "044556677", f"SSN value wrong: {s.ssn!r}"

    # Row 2: "Account 234567890" — 9-digit valid SSN and account.
    suspects = run_one("Account 234567890")
    assert len(suspects) == 1, suspects
    s = suspects[0]
    assert s.can_be_account, f"Account flag wrong: reason={s.reason!r}"
    assert s.ssn == "234567890", f"SSN value wrong: {s.ssn!r}"

    # Row 3: plain "234567890" — nine_digits reason; approvable as account or SSN.
    suspects = run_one("234567890")
    assert len(suspects) == 1, suspects
    s = suspects[0]
    assert s.can_be_account, f"Account flag wrong: reason={s.reason!r}"
    assert s.ssn == "234567890", f"SSN value wrong: {s.ssn!r}"

    # Row 4: "ID-234-56-7890" — ssn_inside; SSN only, not account.
    suspects = run_one("ID-234-56-7890")
    assert len(suspects) >= 1, suspects
    # The main suspect is the one with ssn_inside reason.
    main = next((s for s in suspects if s.reason == "ssn_inside"), None)
    assert main is not None, f"ssn_inside suspect not found: {[s.reason for s in suspects]}"
    assert not main.can_be_account, f"Account flag wrong: reason={main.reason!r}, suggested_id={main.suggested_id!r}"
    assert main.ssn == "234567890", f"SSN value wrong: {main.ssn!r}"

    # Row 5: "AB 7654321" — 7 digits with letter prefix; neither account nor SSN.
    suspects = run_one("AB 7654321")
    assert suspects, "expected at least one suspect"
    # None should be approvable as account or SSN.
    for s in suspects:
        assert not s.ssn, f"SSN should be empty for AB 7654321, got {s.ssn!r}"
        assert not s.can_be_account, f"Account flag wrong for AB 7654321: reason={s.reason!r}"

    # Row 6: "SSN 1234567890" — 10 digits; labelled but can't be normalised to 9.
    suspects = run_one("SSN 1234567890")
    assert suspects, "expected at least one suspect"
    for s in suspects:
        assert not s.ssn, f"SSN should be empty for 10-digit number, got {s.ssn!r}"
        assert not s.can_be_account, f"Account flag wrong for 10-digit: reason={s.reason!r}"

    # Row 7: "44332211-2026" — longer number holding dictionary account ACCT1.
    suspects = run_one("44332211-2026")
    assert suspects, "expected at least one suspect"
    s = suspects[0]
    assert s.reason == "contains", f"Expected reason 'contains', got {s.reason!r}"
    assert not s.can_be_account, f"Account flag wrong for contains: {s.suggested_id!r}"
    assert not s.ssn, f"SSN should be empty for contains, got {s.ssn!r}"


# Scenario: labelled accounts of 6 to 10 digits, one with a letter, and one
# after letters that may belong to it.
# Protects: every plain number of 7 to 9 digits can be made an SSN, also one
# that isn't a valid SSN by the usual rules; the others can't, since the
# scrubber couldn't replace them as one. Each stays listed as an account.
# A failure means the page has no way to say that a number is an SSN, or
# offers it where Scrub again would do nothing or cut a longer number.
@pytest.mark.parametrize("text, ssn", [
    ("Account 765432", ""), ("Account 7654321", "007654321"), ("Account 87654321", "087654321"),
    ("Account 912345678", "912345678"), ("Account 9876543210", ""), ("Account A7654321", ""),
    ("Account AB 7654321", "")])
def test_plain_numbers_can_be_made_an_ssn(tmp_path, make_settings, text, ssn):
    source = tmp_path / "input.csv"
    source.write_text(text, encoding="utf-8")
    [suspect] = run_scrub([source], make_settings()).suspects
    assert suspect.ssn == ssn and suspect.group == "likely"


# Scenario: a number that is already an account in the dictionary stands
# inside something longer, written so that it also looks like an SSN.
# Protects: it isn't offered as an SSN, in any of those layouts.
# A failure means one click turns a known account into XXX-XX-XXXX everywhere.
@pytest.mark.parametrize("text", ["234567890-2026", "SSN: 234567890-2026", "234-56-7890-2026"])
def test_known_account_is_not_offered_as_ssn(tmp_path, make_settings, text):
    source = tmp_path / "input.csv"
    source.write_text(text, encoding="utf-8")
    known = write_dictionary(tmp_path / "known.xlsx", [("234567890", "ACCT1")])
    other = write_dictionary(tmp_path / "other.xlsx", [("44332211", "ACCT1")])

    # With another dictionary the same text is offered, so the check below
    # is about the dictionary and nothing else.
    assert [s.ssn for s in run_scrub([source], make_settings(dictionary=other)).suspects] == ["234567890"]
    assert [s.ssn for s in run_scrub([source], make_settings(dictionary=known)).suspects] == [""]


# Scenario: an SSN is replaced in one file; another file holds the same
# digits without the leading zero, as Excel leaves them.
# Protects: that short form can be approved as the full 9-digit SSN, and
# isn't offered as an account.
# A failure means the page lists part of a known SSN with no way to hide it.
def test_ssn_that_lost_its_zero_can_be_approved(tmp_path, make_settings):
    labelled, short = tmp_path / "a.csv", tmp_path / "b.csv"
    labelled.write_text("SSN 034567890", encoding="utf-8")
    short.write_text("34567890", encoding="utf-8")
    dictionary = write_dictionary(tmp_path / "d.xlsx", [("44332211", "ACCT1")])

    [suspect] = run_scrub([labelled, short], make_settings(dictionary=dictionary)).suspects
    assert (suspect.reason, suspect.ssn, suspect.can_be_account) == ("ssn_elsewhere", "034567890", False)
