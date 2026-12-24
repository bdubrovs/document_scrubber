"""
WHAT IS UNDER TEST
    Account-number detection in scrubber/detectors.py: find_accounts,
    keyword_before (with exclude words) and contains_keyword.

HOW IT WORKS
    Pure functions on strings. A small fake "known" set stands in for the
    dictionary. Every number is made up.
"""

from __future__ import annotations

import time

import pytest

from scrubber.detectors import (
    contains_keyword,
    find_accounts,
    find_formatted_ssns,
    find_review_numbers,
    is_phone_or_zip,
    names_number_column,
    has_code,
    is_bare_heading,
    is_empty_value,
)

KEYWORDS = ("account", "acct", "a/c", "routing")
EXCLUDE = ("phone", "tel", "fax", "zip", "date", "amount", "invoice")
KNOWN = {"12345", "23456"}  # normalised (no leading zeros)


def found(text, column=False, known=KNOWN, min_digits=6, max_digits=17):
    """Return the matched account strings in order."""
    findings = find_accounts(
        text, keywords=KEYWORDS, exclude=EXCLUDE, min_digits=min_digits,
        max_digits=max_digits, is_known=lambda d: d.lstrip("0") in known,
        column_is_account=column, skip=find_formatted_ssns(text))
    return [f.text for f in findings]


# Scenario: new account numbers right after an account keyword.
# Protects: labelled account numbers are caught in common phrasings.
# A failure means account numbers stay in documents.
@pytest.mark.parametrize("text, expected", [
    ("Account: 87654321", ["87654321"]),
    ("Acct # 87654321", ["87654321"]),
    ("Acct. 87654321", ["87654321"]),
    ("acct #87654321", ["87654321"]),
    ("Account number on file: 87654321.", ["87654321"]),
    ("A/C 87654321", ["87654321"]),
    ("Accounts: 87654321", ["87654321"]),
    ("Routing 021000021", ["021000021"]),
    ("ACCOUNT NO. 8765-4321-99", ["8765-4321-99"]),
    ("Account 1234 5678 9012 3456", ["1234 5678 9012 3456"]),
    ("Account Number\n87654321", ["87654321"]),
])
def test_new_accounts_with_keyword(text, expected):
    assert found(text) == expected


# Scenario: lists of account numbers after one keyword.
# Protects: every number in "Accounts: A, B and C" is caught.
# A failure means only the first number of a list is scrubbed.
def test_account_lists_chain():
    assert found("Accounts: 87654321, 76543210 and 65432109; 54321098") == [
        "87654321", "76543210", "65432109", "54321098"]


# Scenario: numbers that must NOT be read as new account numbers.
# Protects: phones, dates, money, short/long numbers, unlabeled numbers and
# numbers after exclude words are left alone.
# A failure means ordinary data is destroyed.
@pytest.mark.parametrize("text", [
    "Order 87654321",                       # no account keyword
    "Account holder phone: 5551234567",     # exclude word in between
    "Account opened, date 20240115",        # exclude word in between
    "Account amount 12345678",              # exclude word in between
    "Account balance $12345678",            # currency
    "Account balance 1234567.89",           # decimal
    "Account balance 1,234,567",            # thousands
    "Account opened 01/15/2024",            # slash date
    "Account 54321",                        # too short (5 digits)
    "Account 123456789012345678",           # too long (18 digits)
    "Account ABC87654321",                  # glued to letters
    "Account REF-87654321",                 # part of a code
    "Account " + "x" * 45 + " 87654321",    # keyword too far away
    "accountant 87654321",                  # keyword inside a word
    "Account: ACCT1. Order 87654321",      # sentence break after a replacement
    "Account was closed by the bank 87654321",  # too many words in between
])
def test_not_new_accounts(text):
    assert found(text) == []


# Scenario: a date written with dashes after an account keyword, in a list
# or under an account column header ("Account Open Date").
# Protects: dates are never taken as NEW account numbers. Before this rule,
# "Account opened 2026-07-12" counted as an account, so that date could be
# replaced in every file of every later run.
# A failure means dates are listed as accounts for the owner to approve.
@pytest.mark.parametrize("text, column, expected", [
    ("Account opened 2026-07-12", False, []),
    ("Acct since 2024-01-15.", False, []),
    ("Account closed on 2025-11-30", False, []),
    ("Account opened 07-12-2026", False, []),
    ("Account opened 31-12-2026", False, []),
    ("Accounts: 87654321, 2026-01-15", False, ["87654321"]),
    ("Accounts: 2026-01-15, 87654321", False, ["87654321"]),  # list goes on
    ("Order 2026-01-15, 87654321", False, []),  # no context: no list
    ("2026-07-12", True, []),
    ("Account 87654321 opened 2026-07-12", False, ["87654321"]),
    # Not dates, so still accounts: wrong month, wrong year, other layouts.
    ("Account 2026-13-12", False, ["2026-13-12"]),
    ("Account 3026-07-12", False, ["3026-07-12"]),
    ("Acct 2024-1234-5678", False, ["2024-1234-5678"]),
    ("Account 13-13-2026", False, ["13-13-2026"]),
])
def test_dashed_dates_are_not_new_accounts(text, column, expected):
    assert found(text, column=column) == expected


# Scenario: a dashed date that IS in the dictionary.
# Protects: the dictionary stays authoritative: an entry is replaced
# wherever it appears, even if it looks like a date.
# A failure means a listed account written like a date survives.
def test_dictionary_entry_shaped_like_a_date_is_still_found():
    assert found("Ref 2026-07-12", known={"20260712"}) == ["2026-07-12"]


# Scenario: an account number, then a new sentence with a phone number.
# Protects: a list only continues through separators, not through words.
# A failure means phone numbers after an account number get scrubbed.
def test_phone_after_account_is_left_alone():
    assert found("Account: 87654321. Call 5551234567") == ["87654321"]


# Scenario: "Account 12345678 2024" (number followed by a year).
# Protects: spaces only join 4-digit groups, so the year isn't swallowed.
# A failure means unrelated numbers after an account get scrubbed.
def test_space_does_not_join_unrelated_number():
    assert found("Account 87654321 2024") == ["87654321"]


# Scenario: a number already in the dictionary, with no keyword at all.
# Protects: known numbers written with at least min_digits digits are caught
# anywhere, in any written form; written short, they need context.
# A failure means a known account survives because it wasn't labelled.
@pytest.mark.parametrize("text, expected", [
    ("Ref 000012345 attached", ["000012345"]),
    ("Ref 12345 attached", []),
    ("Ref 0000-12345 attached", ["0000-12345"]),
    ("12345 and 000023456", ["000023456"]),
])
def test_known_accounts_found_anywhere(text, expected):
    assert found(text) == expected


# Scenario: a cell under an "Account Number" column header.
# Protects: account columns are caught without a keyword in each cell.
# A failure means whole account columns survive in spreadsheets.
def test_column_hint():
    assert found("87654321", column=True) == ["87654321"]
    assert found("87", column=True) == []  # still needs the right length


# Scenario: a formatted SSN next to an account keyword.
# Protects: SSN spans are skipped by the account finder.
# A failure means one value is replaced twice or as the wrong kind.
def test_ssn_span_is_skipped():
    assert found("Account SSN 123-45-6789") == []


# Scenario: custom length range from settings.
# Protects: min_digits/max_digits are honoured.
# A failure means the settings have no effect.
def test_length_range_from_settings():
    assert found("Account 1234", min_digits=4) == ["1234"]
    assert found("Account 87654321", max_digits=7) == []


# Scenario: header text checks.
# Protects: contains_keyword matches whole words, ignoring case.
# A failure means column hints fire on wrong headers or miss right ones.
def test_contains_keyword():
    assert contains_keyword("Customer ACCOUNT Number", KEYWORDS)
    assert not contains_keyword("Accountant", KEYWORDS)
    assert contains_keyword("Bank A/C", KEYWORDS)


# Scenario: short dictionary entries (000012345 matches "12345") in ordinary
# text such as ZIP codes and quantities.
# Protects: a known number written with fewer than min_digits digits is only
# replaced with account context, and exclude words still apply.
# A failure means ZIP codes and quantities are silently replaced with IDs.
def test_short_known_numbers_need_context():
    known = {"12345", "100"}
    assert found("Ship to zip 12345, qty 100 units", known=known) == []
    assert found("Account 12345", known=known) == ["12345"]
    assert found("Account zip 12345", known=known) == []
    assert found("Ref 000012345", known=known) == ["000012345"]


# Scenario: "No." written right before the number, and decimals.
# Protects: a period after a word is allowed; a period after a digit is not.
# A failure means "Account No.98765432" survives, or decimals get scrubbed.
def test_period_before_number():
    assert found("Account No.98765432") == ["98765432"]
    assert found("Account balance 1.98765432") == []


# Scenario: lists where a space alone separates values, and lists where a
# comma, "and", or newline separates them, with both new and known numbers.
# Protects: a space alone continues a list only when the previous number had
# context, and real separators always continue a list.
# A failure means labelled accounts are missed, or unlabelled ones are taken.
@pytest.mark.parametrize("text, expected", [
    # Keyword gives context: space-separated new numbers both found.
    ("Accounts: 12345678 23456789", ["12345678", "23456789"]),
    # Keyword with one number per line: newline is blank, context carries.
    ("Accounts:\n12345678\n23456789", ["12345678", "23456789"]),
    # Comma separator: always a list regardless of context.
    ("Accounts: 12345678, 23456789", ["12345678", "23456789"]),
    # "and" separator: always a list.
    ("Accounts: 12345678 and 23456789", ["12345678", "23456789"]),
    # Known number with keyword context: space-separated new number found.
    ("Account 66001122 77001133", ["66001122", "77001133"]),
    # Known number with comma after it: comma always makes a list.
    ("Paid 66001122, 77001133", ["66001122", "77001133"]),
])
def test_lists_kept(text, expected):
    # 66001122 is in KNOWN so it is accepted anywhere; 77001133 is new.
    known = set(KNOWN) | {"66001122"}
    assert found(text, known=known) == expected
    # On a run's second read the first number is known already: same result.
    assert found(text, known=known | {expected[0]}) == expected


# Scenario: a known account with no keyword, followed by another number with
# only a space or newline between them.
# Protects: a space alone does not extend an unlabelled known account into a
# list; the second number is not replaced but appears in the review list.
# A failure means values next to known accounts in a table are silently scrubbed.
def test_space_is_not_a_list():
    # 66001122 is known but has no account-keyword context in "Paid ...".
    known = set(KNOWN) | {"66001122"}
    is_known = lambda d: d.lstrip("0") in known

    # Space between known and new number.
    text_space = "Paid 66001122 77001133"
    result_space = find_accounts(
        text_space, keywords=KEYWORDS, exclude=EXCLUDE, min_digits=6, max_digits=17,
        is_known=is_known, skip=find_formatted_ssns(text_space))
    assert [f.text for f in result_space] == ["66001122"]
    review_space = find_review_numbers(
        text_space, taken=result_space, exclude=EXCLUDE, min_digits=6)
    assert any(r.text == "77001133" for r in review_space)

    # Newline between known and new number: same behaviour.
    text_nl = "Paid 66001122\n77001133"
    result_nl = find_accounts(
        text_nl, keywords=KEYWORDS, exclude=EXCLUDE, min_digits=6, max_digits=17,
        is_known=is_known, skip=find_formatted_ssns(text_nl))
    assert [f.text for f in result_nl] == ["66001122"]
    review_nl = find_review_numbers(
        text_nl, taken=result_nl, exclude=EXCLUDE, min_digits=6)
    assert any(r.text == "77001133" for r in review_nl)


# Scenario: 5,000 known numbers in one text, all space-separated.
# Protects: the list-context logic is iterative, not recursive, so a long
# list of known numbers never hits Python's recursion limit.
# A failure means processing a file with many known accounts raises an error.
def test_long_known_list_does_not_overflow():
    # Build 5,000 unique 8-digit numbers that are all "known".
    numbers = [str(10000000 + i) for i in range(5000)]
    known_set = set(numbers)
    # The keyword gives the first number context; the rest follow via spaces.
    text = "Accounts: " + " ".join(numbers)
    result = find_accounts(
        text, keywords=KEYWORDS, exclude=EXCLUDE, min_digits=6, max_digits=17,
        is_known=lambda d: d in known_set, skip=[])
    assert len(result) == 5000


# Scenario: headings printed above a column of a PDF table.
# Protects: only a heading that names an account number or SSN counts, not a
# title or another field of the account.
# A failure means account columns are missed, or a column of references under
# a title like "Account Activity" is replaced.
@pytest.mark.parametrize("heading, expected", [
    ("Account Number", True), ("Acct No.", True), ("Account #", True),
    ("From Account", True), ("Routing Number", True), ("Account ID", True),
    ("ACCOUNT", True), ("SSN", True), ("Social Security Number", True),
    ("Account Summary", False), ("Account Activity", False), ("Account Type", False),
    ("Account Holder", False), ("Account Phone Number", False),
    ("Account Activity Reference Number", False), ("Account Notes", False),
    ("Order Number", False), ("Accounting", False),
])
def test_names_number_column(heading, expected):
    keywords = KEYWORDS + ("ssn", "social security")
    assert names_number_column(heading, keywords, EXCLUDE) is expected


# Scenario: phone numbers and ZIP+4 codes, and numbers that only look close.
# Protects: such values under an account heading are listed, not replaced.
# A failure means phones get account IDs, or accounts are left as "phones".
def test_is_phone_or_zip():
    for text in ("555-123-4567", "(555) 123-4567", "12345-6789"):
        assert is_phone_or_zip(text), text
    for text in ("4433221100", "123456-789", "8765-4321-99", "tel 555-123-4567", ""):
        assert not is_phone_or_zip(text), text


# is_bare_heading is asked about account and SSN keywords together.
_HEADING_KEYWORDS = KEYWORDS + ("ssn",)


# Scenario: header texts that are bare account/SSN headings versus ones that
# also contain other words or no keyword at all.
# Protects: is_bare_heading separates a plain "Account Number" label from a
# title like "Account Statement 2026", so tables.py can tell headers from
# titles.
# A failure means title rows are taken as headers, or real headers are skipped.
@pytest.mark.parametrize("text, expected", [
    ("Account", True),
    ("Account Number", True),
    ("Acct #", True),
    ("SSN", True),
    ("Account Number Report", False),
    ("Checking Account", False),
    ("Account Statement 2026", False),
    ("Number", False),  # no account/SSN keyword matched
])
def test_bare_heading(text, expected):
    assert is_bare_heading(text, _HEADING_KEYWORDS) == expected


# Scenario: tokens that look like alphanumeric codes versus plain words and
# plain numbers.
# Protects: has_code rejects labels like "Address 1" so they are not mistaken
# for account codes; "AB1234" is correctly recognised as a code.
# A failure means code cells are accepted as column labels, or codes are
# missed.
@pytest.mark.parametrize("text, expected", [
    ("AB1234", True),
    ("Address 1", False),
    ("2026 Balance", False),
])
def test_has_code(text, expected):
    assert has_code(text) == expected


# Scenario: words for a missing value, alone and with an account keyword,
# and texts that label a column.
# Protects: "Account closed" is read as data, "Account ID" as a label.
# A failure means a data row ends a table's header, or a header is ignored.
@pytest.mark.parametrize("text, expected", [
    ("n/a", True),
    ("None", True),
    ("Account closed", True),
    ("N/A - acct closed.", True),
    ("Closed", False),
    ("Pending", False),
    ("Account", False),
    ("Account ID", False),
    ("Account closed on", False),
    ("Order No", False),
    ("", False),
])
def test_empty_value(text, expected):
    assert is_empty_value(text, _HEADING_KEYWORDS) == expected


# Scenario: an account number found in a column, after a keyword, and in a
# list; the reason field on each Finding records which context was used.
# Protects: suspects.py can group each finding correctly, and the report can
# show why each number was flagged without re-running the detection.
# A failure means every suspect appears as "unlabelled" or no group at all.
def test_reason_for_each_context():
    def reasons(text, column=False):
        findings = find_accounts(
            text, keywords=KEYWORDS, exclude=EXCLUDE, min_digits=6, max_digits=17,
            is_known=lambda d: False, column_is_account=column,
            skip=find_formatted_ssns(text))
        return [f.reason for f in findings]

    # Column context.
    assert reasons("87654321", column=True) == ["column"]
    # Label (keyword) context.
    assert reasons("Account 87654321") == ["label"]
    # List: first by keyword, second by list continuation.
    r = reasons("Account 87654321, 76543210")
    assert r == ["label", "list"]


# Scenario: a cell with 300, then 3,000 groups of 4 digits after an account word,
# with a dictionary account near the end, and one entry of 9 groups.
# Protects: ten times the text takes about ten times as long, not a hundred,
# and the account is still found.
# A failure means one long cell keeps a run busy for minutes.
def test_many_groups_stay_fast():
    def seconds(count):
        """The best of three times for a text with this many groups."""
        text = "Account " + " ".join(["5005"] * count) + " 4433 2211 5005"
        times = []
        for _ in range(3):
            start = time.perf_counter()
            assert "4433 2211" in found(text, known={"44332211"})
            times.append(time.perf_counter() - start)
        return min(times)

    assert seconds(3000) < 40 * max(seconds(300), 0.001)
    longest = " ".join(["1234"] * 9)
    assert longest in found(f"Account {longest} 5005", known={"1234" * 9})
