"""
Tests for the rules behind the page's Dictionary tab.

WHAT IS UNDER TEST
    scrubber/manage.py: open_dictionary, find_entries, check_number,
    add_account, remove_account, undo_removal, and their helpers.

HOW IT WORKS
    Each test writes a small dictionary .xlsx into tmp_path using the
    write_dictionary helper from conftest.py and builds a Settings object
    with make_settings. Numbers are made up; no real account numbers appear
    anywhere in this file.
"""

from __future__ import annotations

import re
from typing import FrozenSet

import pytest

from scrubber.dictionary import AccountDictionary, DictionaryError
from scrubber.manage import (
    NotAccepted,
    OutOfDate,
    add_account,
    check_id,
    check_number,
    find_entries,
    open_dictionary,
    remove_account,
    undo_removal,
    version_of,
)
from tests.conftest import SAMPLE_ROWS, read_dictionary, write_dictionary

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _four_digit_runs(text: str) -> FrozenSet[str]:
    """Return every 4-character run of consecutive decimal digits in text.

    Used to verify error messages don't echo input numbers.
    """
    run = ""
    found: set = set()
    for ch in text:
        if ch.isdecimal():
            run += ch
            if len(run) >= 4:
                found.add(run[-4:])
        else:
            run = ""
    return frozenset(found)


# ---------------------------------------------------------------------------
# test_check_number_refusals
# ---------------------------------------------------------------------------

# Invalid inputs, one or more per rule in check_number (rule 7 has its own test). Each row is
# (typed, expected_message). The IDs in SAMPLE_ROWS are ACCT1-3; "0000-12345"
# normalises to ACCT1 so its message ends "as ACCT1".
_REFUSAL_CASES = [
    # Rule 1: not a string.
    (None, "type an account number"),
    (7, "type an account number"),
    # Rule 1: empty after strip.
    ("", "type an account number"),
    # Rule 1: only spaces.
    ("   ", "type an account number"),
    # Rule 2: too long to be a number, and a character that can't be printed.
    ("1 " * 31, "that is too long, or has characters an account number can't have"),
    ("1234\x005678", "that is too long, or has characters an account number can't have"),
    # Rule 3: has a note embedded after the number.
    ("12345678 (closed)", "type only the number: letters, digits, dashes and spaces, without a note"),
    # Rule 3: contains "/" which isn't a letter, digit, dash or space.
    ("1234/5678", "type only the number: letters, digits, dashes and spaces, without a note"),
    # Rule 3: "$" is not in the allowed character set.
    ("$12345678", "type only the number: letters, digits, dashes and spaces, without a note"),
    # Rule 5: 7 digits but only 3 are significant (four leading zeros).
    ("0000123", "an account number needs at least 4 digits, not counting zeros at the start"),
    # Rule 4: 31 digits exceed the 30-character limit (no leading-zeros issue).
    ("1" * 31, "an account number can have at most 30 letters and digits"),
    # Rule 6: written as a valid SSN ddd-dd-dddd.
    ("123-45-6789", "this is written like an SSN. SSNs never go into the dictionary"),
    ("123 45 6789", "this is written like an SSN. SSNs never go into the dictionary"),
    # Rule 6 again, as Word writes it: non-breaking spaces, non-breaking hyphens.
    ("123\u00a045\u00a06789", "this is written like an SSN. SSNs never go into the dictionary"),
    ("123\u201145\u20116789", "this is written like an SSN. SSNs never go into the dictionary"),
    # Rule 8: already in the dictionary as ACCT1.
    ("0000-12345", "this account is already in the dictionary as ACCT1"),
    # Rule 9: looks like an ACCT ID (has ≥ 4 digits so check 5 passes first).
    ("ACCT1234", "this looks like an account ID, not an account number"),
]


# Scenario: every invalid input from the check_number table.
# Protects: the message is correct and never leaks the typed value.
# A failure means the page would accept a bad number, or its error
# message would contain the number that was typed.
@pytest.mark.parametrize("typed,expected_msg", _REFUSAL_CASES)
def test_check_number_refusals(tmp_path, typed, expected_msg):
    path = write_dictionary(tmp_path / "accounts.xlsx", SAMPLE_ROWS)
    d = AccountDictionary.load(path)

    with pytest.raises(NotAccepted) as exc_info:
        check_number(typed, d, frozenset())

    msg = str(exc_info.value)
    assert msg == expected_msg

    # No 4-digit run from the input may appear in the message.
    if isinstance(typed, str):
        for run in _four_digit_runs(typed):
            assert run not in msg, f"message leaks digit run {run!r}"


# Scenario: a number was approved as an SSN on the Scrub tab, then typed here
# as an account, plain or with dashes in other places.
# Protects: an approved SSN can't be written into the dictionary file.
# A failure means a full SSN is stored on disk in plain text.
@pytest.mark.parametrize("typed", ["523456789", "5234-56789"])
def test_approved_ssn_is_refused(dictionary_path, typed):
    d = AccountDictionary.load(dictionary_path)
    with pytest.raises(NotAccepted, match="approved as an SSN"):
        check_number(typed, d, frozenset({"523-45-6789"}))


# Scenario: the page asks to remove a row that holds no account, or sends
# something that isn't a row number (True counts as 1 in Python).
# Protects: only a row that was really shown can be removed.
# A failure means a broken request empties the header or another row.
@pytest.mark.parametrize("row", [1, 999, -1, True, "2", None, 2.0])
def test_remove_refuses_a_bad_row(make_settings, row):
    settings = make_settings()
    d = open_dictionary(settings)
    before = d.path.read_bytes()
    with pytest.raises(NotAccepted, match="bad choice"):
        remove_account(settings, version_of(d.path, d.stamp), row, True)
    assert d.path.read_bytes() == before
    assert not list(d.path.parent.glob("*.backup-*"))


# ---------------------------------------------------------------------------
# test_add_account_saves_as_written
# ---------------------------------------------------------------------------


# Scenario: add accounts with separators in them, also ones pasted from Word.
# Protects: account_chars is used for storage, so dashes and spaces are
# stripped and the number is stored as a compact run of letters and digits.
# A failure means the stored form doesn't match what the scrubber looks for.
def test_add_account_saves_as_written(make_settings):
    settings = make_settings()
    d = open_dictionary(settings)
    version = version_of(d.path, d.stamp)

    # "0000-776655" → stored as "0000776655", gets ACCT4.
    result1 = add_account(settings, version, "0000-776655", frozenset(), False)
    assert result1.number == "0000776655"
    assert result1.account_id == "ACCT4"
    assert result1.backup is None

    # "AB-1234567" → stored as "AB1234567", gets ACCT5.
    result2 = add_account(settings, result1.version, "AB-1234567", frozenset(), False)
    assert result2.number == "AB1234567"
    assert result2.account_id == "ACCT5"

    # Pasted from Word, with non-breaking spaces between the groups.
    result3 = add_account(settings, result2.version, "4433\u00a02211\u00a05566", frozenset(), False)
    assert result3.number == "443322115566"

    # The file itself holds them as text, zeros kept, below the old rows.
    assert read_dictionary(d.path) == SAMPLE_ROWS + [
        ("0000776655", "ACCT4"), ("AB1234567", "ACCT5"), ("443322115566", "ACCT6")]


# ---------------------------------------------------------------------------
# test_add_notes
# ---------------------------------------------------------------------------


# Scenario: three numbers with different note conditions.
# Protects: the note logic correctly identifies SSN-shaped numbers and short
# numbers, and returns "" for ordinary ones.
# A failure means the page shows a wrong or missing warning to the user.
def test_add_notes(make_settings):
    settings = make_settings()
    d = open_dictionary(settings)
    version = version_of(d.path, d.stamp)

    # 9 valid SSN digits without dashes pass check_number but get an SSN note.
    # (523-45-6789 is not in SSN format so check_number's SSN check doesn't fire.)
    r1 = add_account(settings, version, "523456789", frozenset(), False)
    assert "SSN" in r1.note

    # 5-digit number is below min_digits (default 6) → short note.
    r2 = add_account(settings, r1.version, "55512", frozenset(), False)
    assert "short" in r2.note

    # 8-digit ordinary number → no note.
    r3 = add_account(settings, r2.version, "78901234", frozenset(), False)
    assert r3.note == ""


# ---------------------------------------------------------------------------
# test_find_entries
# ---------------------------------------------------------------------------

# A small dictionary designed so each search condition can be tested
# independently. Numbers are made up and contain no real identifiers.
_FIND_ROWS = [
    ("000012345", "ACCT1"),   # pure-digit, has leading zeros
    ("000067890", "ACCT2"),   # pure-digit, different digits
    ("AB12300",   "ACCT3"),   # has letters A and B
]


# Scenario: find_entries with various search terms on a three-entry dictionary.
# Protects: search by number substring, by digits (stripping leading zeros),
# by letters, by ID, and edge cases ("-", "000", no match, newest first.
# A failure means the tab would show wrong results for a search.
def test_find_entries(tmp_path):
    path = write_dictionary(tmp_path / "accounts.xlsx", _FIND_ROWS)
    d = AccountDictionary.load(path)

    # Empty search → all entries, newest first (reversed file order).
    all_entries = find_entries(d, "")
    assert [e.account_id for e in all_entries] == ["ACCT3", "ACCT2", "ACCT1"]

    # Search by part of a number, which only ACCT1 holds.
    # "234" appears in account_chars("000012345") at positions 5-7.
    # "234" does NOT appear in account_chars("000067890") = "000067890".
    matched_234 = find_entries(d, "234")
    assert [e.account_id for e in matched_234] == ["ACCT1"]

    # Search by ID substring (case-insensitive).
    matched_acct2 = find_entries(d, "ACCT2")
    assert [e.account_id for e in matched_acct2] == ["ACCT2"]

    matched_lower = find_entries(d, "acct")
    assert [e.account_id for e in matched_lower] == ["ACCT3", "ACCT2", "ACCT1"]

    # Search by letters (matches ACCT3 whose number starts with AB).
    matched_letters = find_entries(d, "AB")
    assert [e.account_id for e in matched_letters] == ["ACCT3"]

    # Search "000" matches by account_chars substring (rule 2), not digits
    # (rule 3), because digits_only("000").lstrip("0") is empty.
    matched_000 = find_entries(d, "000")
    matched_ids = {e.account_id for e in matched_000}
    assert "ACCT1" in matched_ids   # "000012345" contains "000"
    assert "ACCT2" in matched_ids   # "000067890" contains "000"
    assert "ACCT3" not in matched_ids  # "AB12300" has no "000" prefix

    # Search with leading-zero stripping (rule 3): "12345" finds "000012345".
    matched_stripped = find_entries(d, "12345")
    assert [e.account_id for e in matched_stripped] == ["ACCT1"]

    # More zeros and dashes than the file has still find the same account.
    assert [e.account_id for e in find_entries(d, "00000-0012-345")] == ["ACCT1"]

    # "-" has no letters, no digits → no match.
    matched_dash = find_entries(d, "-")
    assert matched_dash == []

    # A term that matches nothing at all.
    matched_none = find_entries(d, "ZZZZZZ")
    assert matched_none == []

    # Newest-first order is preserved on a partial search.
    matched_all = find_entries(d, "ACCT")
    assert [e.account_id for e in matched_all] == ["ACCT3", "ACCT2", "ACCT1"]


# ---------------------------------------------------------------------------
# test_undo_restores_the_file_exactly
# ---------------------------------------------------------------------------


# Scenario: add an account, remove it, then undo.
# Protects: the undo puts back the exact bytes that were there before the
# remove, and the next-ID counter is restored so no ID is ever reused.
# A failure means undo corrupts the file or silently bumps the ID counter.
def test_undo_restores_the_file_exactly(make_settings):
    settings = make_settings()

    # Establish the initial version.
    d0 = open_dictionary(settings)
    version0 = version_of(d0.path, d0.stamp)

    # Add an account so there is something to remove.
    added = add_account(settings, version0, "55566677", frozenset(), False)

    # Capture bytes AFTER the add and BEFORE the remove.
    bytes_after_add = d0.path.read_bytes()

    # Find which row the new entry landed on.
    d_after_add = AccountDictionary.load(d0.path)
    new_entry = next(e for e in d_after_add.entries() if e.account_id == added.account_id)

    # Remove that row.
    removed = remove_account(settings, added.version, new_entry.row, False)

    # Undo the remove.
    version_after_undo = undo_removal(removed.undo, settings)

    # The file must be byte-for-byte identical to what it was after the add.
    assert d0.path.read_bytes() == bytes_after_add

    # The returned version must reflect the restored file.
    d_restored = AccountDictionary.load(d0.path)
    assert version_after_undo == version_of(d_restored.path, d_restored.stamp)

    # The next ID after undo must be ACCT5 (ACCT4 was added and is still there).
    assert d_restored.next_ids(1) == ["ACCT5"]


# ---------------------------------------------------------------------------
# test_changes_need_the_version_shown
# ---------------------------------------------------------------------------


# Scenario: attempt to edit with a stale or non-string version.
# Protects: a concurrent edit from another browser tab, another run, or
# a manual Excel change is always detected before anything is saved.
# A failure means two concurrent edits could silently overwrite each other.
def test_changes_need_the_version_shown(make_settings, tmp_path):
    settings = make_settings()
    d = open_dictionary(settings)
    version_v1 = version_of(d.path, d.stamp)

    # Add an account to advance the file to version V2.
    added = add_account(settings, version_v1, "55566677", frozenset(), False)
    bytes_v2 = d.path.read_bytes()

    # Using the old version V1 must raise OutOfDate; bytes stay at V2.
    with pytest.raises(OutOfDate):
        add_account(settings, version_v1, "78901234", frozenset(), False)
    assert d.path.read_bytes() == bytes_v2

    # A non-string version must also raise OutOfDate.
    with pytest.raises(OutOfDate):
        add_account(settings, None, "78901234", frozenset(), False)
    assert d.path.read_bytes() == bytes_v2

    # Using the correct version V2 succeeds.
    add_account(settings, added.version, "78901234", frozenset(), False)


# ---------------------------------------------------------------------------
# test_undo_with_another_dictionary_in_settings
# ---------------------------------------------------------------------------


# Scenario: settings are changed to point at another file before undo.
# Protects: undo is refused rather than applied to the wrong dictionary.
# A failure means an undo token for file A could silently overwrite file B.
def test_undo_with_another_dictionary_in_settings(make_settings, tmp_path):
    settings = make_settings()
    d = open_dictionary(settings)
    version = version_of(d.path, d.stamp)

    # Add and then remove an account to get an undo token.
    added = add_account(settings, version, "55566677", frozenset(), False)
    d2 = AccountDictionary.load(d.path)
    entry = next(e for e in d2.entries() if e.account_id == added.account_id)
    removed = remove_account(settings, added.version, entry.row, False)

    # Build a second, separate dictionary.
    other_path = write_dictionary(tmp_path / "other.xlsx", SAMPLE_ROWS)
    other_settings = make_settings(dictionary=other_path)

    # undo_removal must refuse because settings now names a different file.
    with pytest.raises(OutOfDate):
        undo_removal(removed.undo, other_settings)


# ---------------------------------------------------------------------------
# test_link_stays_a_link
# ---------------------------------------------------------------------------


# Scenario: add, remove and undo through a symlink to the dictionary.
# Protects: full_path resolves the link the same way on each call, so
# version_of is consistent and the undo path check passes.
# The link itself must stay a link, not become a separate copy of the file.
# A failure means symlinks break undo, or the linked dictionary silently stops
# getting the changes made here.
def test_link_stays_a_link(make_settings, tmp_path):
    # Create a real dictionary and a symlink to it.
    real = tmp_path / "real_accounts.xlsx"
    write_dictionary(real, SAMPLE_ROWS)
    link = tmp_path / "link_accounts.xlsx"
    try:
        link.symlink_to(real)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks not available on this platform")

    settings = make_settings(dictionary=link)

    d = open_dictionary(settings)
    version = version_of(d.path, d.stamp)

    # Add an account through the link.
    added = add_account(settings, version, "55566677", frozenset(), False)
    assert link.is_symlink() and ("55566677", "ACCT4") in read_dictionary(real)

    # Remove it.
    d2 = AccountDictionary.load(d.path)
    entry = next(e for e in d2.entries() if e.account_id == added.account_id)
    removed = remove_account(settings, added.version, entry.row, False)
    assert link.is_symlink()
    assert not AccountDictionary.load(real).is_known("55566677")

    # Undo succeeds because full_path(link) == undo.path (both resolve to real).
    new_version = undo_removal(removed.undo, settings)
    assert link.is_symlink()
    assert AccountDictionary.load(real).is_known("55566677")
    restored = open_dictionary(settings)
    assert new_version == version_of(restored.path, restored.stamp)


# ---------------------------------------------------------------------------
# test_os_errors_are_explained
# ---------------------------------------------------------------------------


# Scenario: save, remove, and restore each raise PermissionError.
# Protects: the caller always gets a DictionaryError that names the file
# (not the full path) so the user can act on it.
# A failure means an OS error leaks as an unexpected exception, or the
# message contains the full folder path, exposing the user's home directory.
def test_os_errors_are_explained(make_settings, monkeypatch):
    settings = make_settings()
    d = open_dictionary(settings)
    version = version_of(d.path, d.stamp)
    file_name = d.path.name

    # --- save raises PermissionError in add_account ---
    def bad_save(self, backup):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(AccountDictionary, "save", bad_save)
    with pytest.raises(DictionaryError) as exc_info:
        add_account(settings, version, "55566677", frozenset(), False)
    msg = str(exc_info.value)
    assert file_name in msg
    assert str(d.path.parent) not in msg
    monkeypatch.undo()

    # --- remove raises PermissionError in remove_account ---
    # First add an account to have something to remove, then patch remove.
    added = add_account(settings, version, "55566677", frozenset(), False)
    d2 = AccountDictionary.load(d.path)
    entry = next(e for e in d2.entries() if e.account_id == added.account_id)

    def bad_remove(self, row, backup):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(AccountDictionary, "remove", bad_remove)
    with pytest.raises(DictionaryError) as exc_info:
        remove_account(settings, added.version, entry.row, False)
    msg = str(exc_info.value)
    assert file_name in msg
    assert str(d.path.parent) not in msg
    monkeypatch.undo()

    # --- restore raises PermissionError in undo_removal ---
    removed = remove_account(settings, added.version, entry.row, False)
    import scrubber.manage as manage_mod

    def bad_restore(path, content, expected):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(manage_mod, "restore", bad_restore)
    with pytest.raises(DictionaryError) as exc_info:
        undo_removal(removed.undo, settings)
    msg = str(exc_info.value)
    assert file_name in msg
    assert str(d.path.parent) not in msg


# ---------------------------------------------------------------------------
# test_repr_holds_no_number
# ---------------------------------------------------------------------------


# Scenario: repr of AddedAccount, RemovedAccount and Undo after a full cycle.
# Protects: a number is never printed in a log line, traceback or debug
# output by any of these data classes.
# A failure means account numbers can be exposed in server logs.
def test_repr_holds_no_number(make_settings):
    settings = make_settings()
    d = open_dictionary(settings)
    version = version_of(d.path, d.stamp)

    # Use a distinctive number that is easy to search for in repr strings.
    added = add_account(settings, version, "56789012", frozenset(), False)
    number = added.number  # "56789012"

    # AddedAccount.number is field(repr=False).
    r_add = repr(added)
    assert number not in r_add

    # Find and remove the entry to get RemovedAccount and Undo.
    d2 = AccountDictionary.load(d.path)
    entry = next(e for e in d2.entries() if e.account_id == added.account_id)
    removed = remove_account(settings, added.version, entry.row, False)

    # Undo.content (file bytes) and Undo.account_id are field(repr=False).
    r_undo = repr(removed.undo)
    assert number not in r_undo

    # RemovedAccount itself must not leak the number either.
    r_removed = repr(removed)
    assert number not in r_removed


# ---------------------------------------------------------------------------
# An ID typed by the person
# ---------------------------------------------------------------------------


# Scenario: accounts are added with an ID of the person's own (one with Word's
# non-breaking dash), then one without.
# Protects: the typed ID is saved with the number, and the automatic numbering
# goes on as if those accounts weren't there.
# A failure means the ID the person chose is ignored, or ACCT numbers skip.
def test_add_with_own_id(make_settings):
    settings = make_settings()
    d = open_dictionary(settings)
    first = add_account(settings, version_of(d.path, d.stamp), "55566677", frozenset(), False, " SMITH-1 ")
    second = add_account(settings, first.version, "66677788", frozenset(), False, "Lee\u2011savings_2")
    third = add_account(settings, second.version, "77788899", frozenset(), False, "  ")
    assert [first.account_id, second.account_id, third.account_id] == ["SMITH-1", "Lee-savings_2", "ACCT4"]
    assert read_dictionary(d.path) == SAMPLE_ROWS + [
        ("55566677", "SMITH-1"), ("66677788", "Lee-savings_2"), ("77788899", "ACCT4")]


# Scenario: IDs that break one rule each, for the number AB-5556677, in a
# dictionary that also holds 44332211 and the ID CUST-7.
# Protects: an ID can't be a formula, carry an account number or SSN into the
# copies, stand for two accounts, or bring back a removed ACCT ID. The message
# doesn't quote a number.
# A failure means one of those gets into the dictionary and every later copy.
@pytest.mark.parametrize("typed, message", [
    (7, "as text"), (["X"], "as text"),
    ("=SMITH", "starts with a letter"), ("7SMITH", "starts with a letter"), ("12345", "starts with a letter"),
    ("SMITH 1", "starts with a letter"), ("SMITH--1", "starts with a letter"), ("SMITH-", "starts with a letter"),
    ("SM\u00cfTH", "starts with a letter"), ("SMITH\n1", "starts with a letter"), ("S" * 31, "at most 30"),
    ("ACCT2", "automatically"), ("acct-0099", "automatically"), ("ACCT_5", "automatically"),
    ("C-523-45-6789", "at most 8 digits"),
    ("X-44332211", "contains an account number"), ("X4433-2211", "contains an account number"),
    ("my-ab5556677", "contains an account number"),
    ("CUST-7", "already has the ID CUST-7"), ("cust7", "already has the ID CUST-7"),
])
def test_own_id_refusals(tmp_path, typed, message):
    path = write_dictionary(tmp_path / "a.xlsx", [("0044332211", "CUST-7"), ("12", "ACCT1")])
    with pytest.raises(NotAccepted, match=message) as refused:
        check_id(typed, "AB-5556677", AccountDictionary.load(path), frozenset())
    assert not re.search(r"\d{4}", str(refused.value))


# Scenario: the ID holds the whole number it stands for, then only its last
# four digits; and a 2-digit number in the file occurs in an ID.
# Protects: the number itself never comes back through its ID, while a harmless
# ID is accepted.
# A failure means scrubbed copies show the account number, or useful IDs are refused.
def test_own_id_and_its_number(tmp_path):
    d = AccountDictionary.load(write_dictionary(tmp_path / "a.xlsx", [("12", "ACCT1")]))
    with pytest.raises(NotAccepted, match="contains an account number"):
        check_id("CUST-5556677", "000-5556677", d, frozenset())
    assert check_id("CUST-6677", "000-5556677", d, frozenset()) == "CUST-6677"
    assert check_id("UNIT-128", "5556677", d, frozenset()) == "UNIT-128"


# Scenario: an SSN that starts with a zero was approved on the Scrub tab, and
# an ID holds its other 8 digits; without that SSN the ID is fine.
# Protects: an ID can't bring back an approved SSN, not even without its zero.
# A failure means nearly all of an SSN is readable in every copy.
def test_own_id_with_an_approved_ssn(make_settings):
    settings = make_settings()
    d = open_dictionary(settings)
    version, before = version_of(d.path, d.stamp), d.path.read_bytes()
    with pytest.raises(NotAccepted, match="digits of an SSN you approved") as refused:
        add_account(settings, version, "55566677", frozenset({"034991122"}), False, "REF-3499-1122")
    assert not re.search(r"\d", str(refused.value)) and d.path.read_bytes() == before
    assert add_account(settings, version, "55566677", frozenset(), False, "REF-3499-1122").account_id == "REF-3499-1122"


# Scenario: a number is replaced by an ID of the person's own that has many
# digits or the word "account" in it, and the copy is scrubbed again.
# Protects: the second run changes nothing and lists nothing new.
# A failure means a typed ID is itself taken for an account number.
@pytest.mark.parametrize("own_id", ["CUST-1700123", "A7654321", "Account-Smith", "SSN-1", "ID-65-43-21"])
def test_own_id_survives_a_second_scrub(make_settings, own_id):
    from scrubber.scrub import TextScrubber

    settings = make_settings()
    d = open_dictionary(settings)
    add_account(settings, version_of(d.path, d.stamp), "443322115566", frozenset(), False, own_id)
    d = open_dictionary(settings)
    once, _ = TextScrubber(settings, d).scrub("Account 443322115566, paid $1,234.56", "x")
    again = TextScrubber(settings, d)
    assert once == f"Account {own_id}, paid $1,234.56"
    assert again.scrub(once, "x") == (once, []) and again.take_suspects() == []
