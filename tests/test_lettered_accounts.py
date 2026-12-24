"""
WHAT IS UNDER TEST
    Account numbers that mix letters and digits (AB1234567):
    detectors.find_lettered_accounts / is_account_number_header /
    account_key, the dictionary's handling of such numbers, the scrubber's
    with_letters setting (off / column / review / keyword), masking, the
    post-save safety check and a CSV round trip.

HOW IT WORKS
    Detector tests are pure functions on strings with a fake "known" set.
    The rest build a TextScrubber from a temporary dictionary. Every
    account number is made up.
"""

from __future__ import annotations

import pytest

from scrubber.detectors import (
    Finding,
    account_key,
    find_lettered_accounts,
    is_account_number_header,
)
from scrubber.dictionary import AccountDictionary, DictionaryError, looks_like_new_id
from scrubber.handlers.csv_handler import scrub_csv
from scrubber.safety import leftover_reason
from scrubber.scrub import Replacement, TextScrubber, mask_account
from scrubber.settings import SettingsError, load_settings
from scrubber.suspects import Sighting
from tests.conftest import approve, write_dictionary

KEYWORDS = ("account", "acct", "a/c", "routing")
EXCLUDE = ("phone", "tel", "fax", "zip", "date", "amount", "invoice")
KNOWN = {"KX4455667"}


def lettered(text, policy="review", column=False, known=KNOWN):
    """Return (replaced texts, review texts)."""
    findings, review = find_lettered_accounts(
        text, keywords=KEYWORDS, exclude=EXCLUDE, min_digits=6, max_digits=17,
        is_known=lambda t: account_key(t) in known,
        is_id=looks_like_new_id,
        policy=policy, column_is_account_number=column)
    return [f.text for f in findings], [r.text for r in review]


# ---------------------------------------------------------------- keys
# Scenario: the same lettered number written in different ways.
# Protects: case, dashes and spaces never make two accounts out of one, and
# a lettered number never equals a digits-only one.
# A failure means the same account gets two IDs, or two accounts share one.
def test_account_key_with_letters():
    assert account_key("ab-0123456") == account_key("AB 0123456") == "AB0123456"
    assert account_key("AB0123456") != account_key("0123456")
    assert account_key("0000-12345") == "12345"  # digits-only rule unchanged


# Scenario: column headers, the "dead giveaway" for lettered numbers.
# Protects: only headers naming the NUMBER count; ID, type and holder
# columns never do.
# A failure means ACCT1 IDs or words like "Checking" get scrubbed.
@pytest.mark.parametrize("header, expected", [
    ("Account Number", True), ("Acct No", True), ("Account #", True),
    ("ACCOUNT NUM", True), ("Routing Number", True),
    ("Account", False), ("Account ID", False), ("Account ID Number", False),
    ("Account Type", False), ("Account Holder", False),
    ("Invoice Number", False), ("Account Phone Number", False),
])
def test_account_number_header(header, expected):
    assert is_account_number_header(header, KEYWORDS, EXCLUDE) is expected


# ------------------------------------------------------------- detector
# Scenario: a dictionary entry with letters, written anywhere.
# Protects: the user's rule "in the dictionary, even with letters: replace".
# A failure means a known lettered account stays readable.
@pytest.mark.parametrize("policy", ["off", "column", "review", "keyword"])
def test_known_lettered_replaced_anywhere(policy):
    assert lettered("ref kx-4455667 sent", policy=policy) == (["kx-4455667"], [])


# Scenario: each policy, for a new lettered number after a keyword and in
# an account-number column.
# Protects: the confidence levels promised in settings.example.ini.
# A failure means a policy replaces too much or too little.
@pytest.mark.parametrize("policy, after_keyword, in_column", [
    ("off", ([], []), ([], [])),
    ("column", ([], []), (["AB1234567"], [])),
    ("review", ([], ["AB1234567"]), (["AB1234567"], [])),
    ("keyword", (["AB1234567"], []), (["AB1234567"], [])),
])
def test_policies(policy, after_keyword, in_column):
    assert lettered("Account: AB1234567", policy=policy) == after_keyword
    assert lettered("AB1234567", policy=policy, column=True) == in_column


# Scenario: values with letters that are not account numbers.
# Protects: words, short codes, our own IDs, digits-only numbers (handled
# elsewhere), SSNs, glued codes and exclude words are never taken.
# A failure means ordinary text is listed as an account.
@pytest.mark.parametrize("text", [
    "Checking",               # no digits
    "SAVINGS2",               # too few digits
    "COVID-19",
    "Q3FY24",
    "ACCT4",                  # one of our IDs
    "acct0042",               # ours too: any case, zero padding
    "87654321",               # digits only: find_accounts' job
    "AB12",                   # too short
    "ABCDEFGHIJ12345678901",  # too long
    "refAB1234567-",          # a dash ends no number
    "078-05-1120",            # an SSN
])
def test_not_lettered_accounts(text):
    assert lettered(text, policy="keyword", column=True) == ([], [])


# Scenario: a value with letters next to an underscore, in an account column.
# Protects: "_" ends a value like a space does; here the column labels it.
# A failure means an account written like this is not listed.
def test_lettered_beside_an_underscore():
    assert lettered("ref_AB1234567", policy="keyword", column=True) == (["AB1234567"], [])
    assert lettered("ref_AB1234567", policy="keyword") == ([], [])


# Scenario: an exclude word between the keyword and a lettered value.
# Protects: "Account holder phone: ..." style text.
# A failure means non-account codes get listed or replaced.
def test_exclude_word_blocks_keyword():
    assert lettered("Account invoice AB1234567", policy="keyword") == ([], [])


# Scenario: a list of lettered accounts after one keyword.
# Protects: list chaining works as for digits; in review mode every value
# in the list is listed.
# A failure means only the first value of a list is caught, and the others
# stay in the output with nobody told.
def test_lettered_list():
    text = "Accounts: AB1234567, CD7654321 and EF1111222"
    assert lettered(text, policy="keyword")[0] == ["AB1234567", "CD7654321", "EF1111222"]
    assert lettered(text, policy="review") == ([], ["AB1234567", "CD7654321", "EF1111222"])


# Scenario: a known number written short, and a lettered value after an SSN.
# Protects: short known values need context; SSN spans are never reused.
# A failure means ZIP-like fragments are replaced or SSNs double-counted.
def test_known_short_needs_context_and_skip():
    assert lettered("ref KX445", known={"KX445"}) == ([], [])
    assert lettered("acct KX445", known={"KX445"}) == (["KX445"], [])
    assert lettered("ID-078-05-1120", policy="keyword", column=True) == (["ID-078-05-1120"], [])


# ----------------------------------------------------------- dictionary
@pytest.fixture
def lettered_dictionary(tmp_path):
    return write_dictionary(tmp_path / "accounts.xlsx",
                            [("000012345", "ACCT1"), ("KX-4455667", "ACCT2")])


def make(make_settings, path, **changes):
    return TextScrubber(make_settings(dictionary=path, **changes), AccountDictionary.load(path))


# Scenario: a lettered entry in the Excel dictionary, found in free text.
# Protects: the user's rule, end to end through the real dictionary.
# A failure means known lettered accounts stay readable.
def test_dictionary_lettered_entry(make_settings, lettered_dictionary):
    s = make(make_settings, lettered_dictionary, with_letters="off")
    out, records = s.scrub("Paid from kx4455667 today", "A1")
    assert out == "Paid from ACCT2 today"
    assert [r.original for r in records] == ["kx4455667"]


# Scenario: a new lettered number in an "Account Number" column, scrubbed
# before and after it is approved, under both settings that list it.
# Protects: it is left and listed whole; approved, it is stored with its
# letters and replaced; a second run over the output (which now holds ACCT3)
# changes nothing.
# A failure means it is replaced unasked, IDs get re-scrubbed or letters are
# lost from the file.
@pytest.mark.parametrize("policy", ["review", "keyword"])
def test_new_lettered_listed_and_ids_not_rescrubbed(make_settings, lettered_dictionary, policy):
    s = make(make_settings, lettered_dictionary, with_letters=policy)
    assert s.scrub("ab-7654321", "B2", column_header="Account Number") == ("ab-7654321", [])
    assert approve(s) == ["ab-7654321"]
    out, _ = s.scrub("ab-7654321", "B2", column_header="Account Number")
    assert out == "ACCT3"
    assert s.dictionary.new_rows == [("ab7654321", "ACCT3")]
    assert s.scrub(out, "B2", column_header="Account Number") == ("ACCT3", [])
    assert s.scrub("AB7654321", "B3")[0] == "ACCT3"  # now known: anywhere


# Scenario: a dictionary with older-style IDs (ACC001, CUST17), and output
# from an earlier version that holds them, scrubbed again.
# Protects: IDs already in the file are never taken for new lettered
# account numbers, even though they no longer look like ACCT IDs.
# A failure means re-scrubbing old output turns ACC001 into a new ACCT ID.
def test_older_style_ids_in_file_not_rescrubbed(make_settings, tmp_path):
    path = write_dictionary(tmp_path / "accounts.xlsx",
                            [("000012345", "ACC001"), ("000023456", "CUST17")])
    s = make(make_settings, path, with_letters="keyword")
    assert s.dictionary.is_id("ACC001") and s.dictionary.is_id("CUST17")
    assert s.dictionary.is_id("acct0042") and not s.dictionary.is_id("AB1234567")
    text = "Account ACC001, account CUST17"
    assert s.scrub(text, "A1") == (text, [])
    assert s.scrub("ACC001", "B2", column_header="Account Number") == ("ACC001", [])
    assert s.dictionary.new_rows == []


# Scenario: review mode with a lettered value after "account".
# Protects: it is listed and not replaced, also with review_numbers off: that
# setting only leaves out numbers with no label.
# A failure means guesses are replaced, or go unseen.
def test_review_mode_lists(make_settings, lettered_dictionary):
    s = make(make_settings, lettered_dictionary)
    assert s.scrub("Account AB7654321", "C1") == ("Account AB7654321", [])
    assert s.take_suspects() == [Sighting("AB7654321", "C1", "label")]
    quiet = make(make_settings, lettered_dictionary, review_numbers=False)
    quiet.scrub("Account AB7654321", "C1")
    assert quiet.take_suspects() == [Sighting("AB7654321", "C1", "label")]


# Scenario: last3 mode with a dictionary account, a new one and an ID.
# Protects: the known one is masked to its last 3 characters, the new one is
# left and listed, and IDs are still never taken.
# A failure means letters leak in last3 mode, or an unapproved number is masked.
def test_last3_mode(make_settings, lettered_dictionary):
    s = make(make_settings, lettered_dictionary, mode="last3", with_letters="keyword")
    text = "acct KX-4455667, AB-1234567, ACCT42"
    assert s.scrub(text, "D1")[0] == "acct **-****667, AB-1234567, ACCT42"
    assert [i.original for i in s.take_suspects()] == ["AB-1234567"]
    assert mask_account("AB1234567") == "******567"


# Scenario: a lettered number still in the output after it was replaced
# (written in another case or with a dash).
# Protects: the post-save check blocks the file.
# A failure means an unsafe file reaches the output folder.
def test_safety_check_lettered():
    record = Replacement("account", "AB1234567", "ACCT3", "A1")
    assert leftover_reason(["ok ACCT3"], [record], 6) is None
    assert leftover_reason(["left ab-1234567"], [record], 6) == \
        "a replaced account value is still readable"


# Scenario: the with_letters setting in settings.ini.
# Protects: the default, a valid value and a typo.
# A failure means the setting is ignored or a typo is accepted.
def test_setting(tmp_path):
    ini = tmp_path / "s.ini"
    ini.write_text("", encoding="utf-8")
    assert load_settings(ini).with_letters == "review"
    ini.write_text("[accounts]\nwith_letters = Keyword\n", encoding="utf-8")
    assert load_settings(ini).with_letters == "keyword"
    ini.write_text("[accounts]\nwith_letters = maybe\n", encoding="utf-8")
    with pytest.raises(SettingsError):
        load_settings(ini)


# Scenario: a CSV export with an "Account Number" column of lettered
# numbers next to an "Account ID" and "Account Type" column.
# Protects: the column rule, end to end through a real file.
# A failure means the column is missed or IDs/types are scrubbed.
def test_csv_round_trip(tmp_path, make_settings, lettered_dictionary):
    s = make(make_settings, lettered_dictionary)
    source, target = tmp_path / "in.csv", tmp_path / "out.csv"
    source.write_text("Account Number,Account ID,Account Type\n"
                      "AB7654321,ACCT1,Savings2024A\n", encoding="utf-8")
    scrub_csv(source, target, s)
    assert approve(s) == ["AB7654321"]
    scrub_csv(source, target, s)
    assert target.read_text(encoding="utf-8").splitlines()[1] == "ACCT3,ACCT1,Savings2024A"


# Scenario: a dictionary entry with letters, written with spaces, including
# next to a digits-only number, after a keyword and in a longer sentence.
# Protects: spaces don't matter for known numbers, and the whole number is
# replaced, not just its digits.
# A failure means a known account stays readable, or half of it does.
@pytest.mark.parametrize("policy", ["off", "review", "keyword"])
@pytest.mark.parametrize("text, expected", [
    ("Ref KX 4455667 closed", "Ref ACCT2 closed"),
    ("Ref kx 4455 667 closed", "Ref ACCT2 closed"),
    ("Ref KX\u00a04455667", "Ref ACCT2"),
    ("Account KX 4455667", "Account ACCT2"),
    ("000012345 KX 4455667, KX-4455667", "ACCT1 ACCT2, ACCT2"),
    ("AKX 4455667", "AKX 4455667"),        # another code
    ("KX 4455667-1", "KX 4455667-1"),      # another number
])
def test_known_written_with_spaces(make_settings, lettered_dictionary, policy, text, expected):
    s = make(make_settings, lettered_dictionary, with_letters=policy)
    out, records = s.scrub(text, "A1")
    assert out == expected
    assert s.dictionary.new_rows == []
    assert leftover_reason([out], records, 6) is None
    assert s.scrub(out, "A1") == (out, [])


# Scenario: a labelled list whose middle entry is a dictionary number written
# with a space, then the same entry with no label or list before it.
# Protects: a list goes on past such an entry, so the new number after it is
# listed (or replaced); without a label the space still ends it.
# A failure means a labelled account stays in the file and nobody is told.
def test_list_goes_on_past_a_spaced_entry():
    labelled = "Acct 11112222, KX 4455667 CD8800113"
    first = find_lettered_accounts(
        labelled, keywords=KEYWORDS, exclude=EXCLUDE, min_digits=6, max_digits=17,
        is_known=lambda t: account_key(t) in KNOWN, is_id=looks_like_new_id, policy="review",
        digit_accounts=[Finding(5, 13, "account", "11112222")])
    assert [f.text for f in first[0]] == ["KX 4455667"]
    assert [r.text for r in first[1]] == ["CD8800113"]
    # The same when the entry before it has letters too.
    assert lettered("Acct EF7700113, KX 4455667 CD8800113", policy="keyword")[0] == [
        "KX 4455667", "EF7700113", "CD8800113"]
    # No label: the number is listed whatever the policy, never replaced.
    for policy in ("review", "keyword"):
        assert lettered("Paid KX 4455667 CD8800113", policy=policy) == (
            ["KX 4455667"], ["CD8800113"])


# Scenario: the replaced number is still in the output, with a space in it.
# Protects: the post-save check reads spaces the way the scrubber does.
# A failure means an unsafe file reaches the output folder.
def test_safety_check_spaced():
    record = Replacement("account", "AB1234567", "ACCT3", "A1")
    assert leftover_reason(["left ab 1234 567"], [record], 6) == \
        "a replaced account value is still readable"


# Scenario: longer codes that contain a replaced number.
# Protects: they are other codes, so they don't block the file; the number
# itself after "_" still does.
# A failure means a good file is refused because of an unrelated code.
def test_safety_check_longer_codes_pass():
    record = Replacement("account", "AB1234567", "ACCT3", "A1")
    assert leftover_reason(["CAB1234567", "AB1234567X", "AB12345678"], [record], 6) is None
    assert leftover_reason(["ref_AB1234567"], [record], 6) is not None


# Scenario: lists mixing digits-only and lettered accounts.
# Protects: a lettered account after a digits-only one is listed, and replaced
# once approved; with only a space between them it is another field.
# A failure means an account in a list is left in place unseen.
@pytest.mark.parametrize("policy", ["review", "keyword"])
def test_mixed_list(make_settings, lettered_dictionary, policy):
    text = "Accounts: 12345678, AB1234567 and CD7654321"
    s = make(make_settings, lettered_dictionary, with_letters=policy)
    assert s.scrub(text, "A1") == (text, [])
    assert approve(s) == ["12345678", "AB1234567", "CD7654321"]
    assert s.scrub(text, "A1")[0] == "Accounts: ACCT3, ACCT4 and ACCT5"
    assert s.scrub("000012345 INV20240115", "A2")[0] == "ACCT1 INV20240115"
    assert [i.reason for i in s.take_suspects()] == ["beside"]
    s.scrub("KX 4455667, EF1111222", "A3")
    assert approve(s) == ["EF1111222"]
    assert s.scrub("KX 4455667, EF1111222", "A3")[0] == "ACCT2, ACCT6"


# Scenario: dates with letters after an account keyword, in a column and in
# a list.
# Protects: they are never new account numbers, and a list goes on past one.
# A failure means a date is listed as an account, and if approved, replaced in
# every file.
@pytest.mark.parametrize("date", [
    "15-Jan-2024", "5-sept-24", "15JAN2024", "1st-March-2024", "2024-Jan-15",
    "Jan-15-2024", "2024-01-15T10", "20240115T103000Z",
])
def test_lettered_dates_never_new(date):
    assert lettered(f"Account opened {date}", policy="keyword") == ([], [])
    assert lettered(f"Account opened {date}", policy="review") == ([], [])
    assert lettered(date, column=True) == ([], [])
    assert lettered(f"Accounts: {date}, AB1234567", policy="keyword")[0] == ["AB1234567"]


# Scenario: dictionary rows with a note in the Account Number cell.
# Protects: the run stops and names the row, without showing the number.
# A failure means the row matches nothing and the account silently stays in
# every document.
@pytest.mark.parametrize("cell", [
    "12345678 (closed)", "12345678 old", "Checking 12345678", "12345678-closed", "12345678/AB",
])
def test_dictionary_note_refused(tmp_path, cell):
    path = write_dictionary(tmp_path / "accounts.xlsx", [(cell, "ACCT1")])
    with pytest.raises(DictionaryError, match="row 2 Account Number holds a word") as error:
        AccountDictionary.load(path)
    assert "12345678" not in str(error.value)


# Scenario: ordinary ways to type a number, with and without letters.
# Protects: they still load.
# A failure means a good dictionary is refused.
@pytest.mark.parametrize("cell", [
    "AB1234567", "AB 1234567", "12-AB-34567", "1234567-AB", "GB29ABCD60161331", "0000-12345", "#12345678",
])
def test_dictionary_plain_numbers_load(tmp_path, cell):
    path = write_dictionary(tmp_path / "accounts.xlsx", [(cell, "ACCT1")])
    assert AccountDictionary.load(path).id_for(cell) == ("ACCT1", False)


# Scenario: a digits-only account after one with letters, in lists that
# switch kind more than once, under every policy.
# Protects: the digits-only numbers are listed whatever with_letters says
# about the others ("review" and "keyword" list the same), nothing is
# replaced before it is approved, and a second scrub changes nothing.
# A failure means a labelled account number stays in the output unlisted.
@pytest.mark.parametrize("policy, listed, expected", [
    ("off", ["12345678", "23456789"], "Accounts: AB1234567, ACCT3, CD7654321 and ACCT4"),
    ("column", ["12345678", "23456789"], "Accounts: AB1234567, ACCT3, CD7654321 and ACCT4"),
    ("review", ["AB1234567", "12345678", "CD7654321", "23456789"],
     "Accounts: ACCT3, ACCT4, ACCT5 and ACCT6"),
    ("keyword", ["AB1234567", "12345678", "CD7654321", "23456789"],
     "Accounts: ACCT3, ACCT4, ACCT5 and ACCT6"),
])
def test_digits_after_lettered_in_list(make_settings, lettered_dictionary, policy, listed, expected):
    text = "Accounts: AB1234567, 12345678, CD7654321 and 23456789"
    s = make(make_settings, lettered_dictionary, with_letters=policy)
    assert s.scrub(text, "A1") == (text, [])
    assert approve(s) == listed
    out, records = s.scrub(text, "A1")
    assert out == expected
    assert s.scrub(out, "A1") == (out, [])
    assert leftover_reason([out], records, 6) is None


# Scenario: a digits-only number after a lettered one that is not a list, or
# not a list of accounts.
# Protects: an exclude word, a sentence, just a space, or no account word at
# all leaves the number alone.
# A failure means phone, order or reference numbers are scrubbed.
@pytest.mark.parametrize("policy", ["review", "keyword"])
@pytest.mark.parametrize("text, kept", [
    ("Account AB1234567, phone 5551234567", "5551234567"),
    ("Account AB1234567. Order 34567890", "34567890"),
    ("Account AB1234567 34567890", "34567890"),
    ("Ref AB1234567, 34567890", "34567890"),
])
def test_digits_after_lettered_not_a_list(make_settings, lettered_dictionary, policy, text, kept):
    s = make(make_settings, lettered_dictionary, with_letters=policy)
    assert kept in s.scrub(text, "A1")[0]


# Scenario: the first account in the list is a known one, written with a
# space, and a formatted SSN sits in another list.
# Protects: known numbers start a list too, and SSNs stay SSNs.
# A failure means the next account is missed, or an SSN is listed as one.
def test_list_after_known_lettered_and_ssn(make_settings, lettered_dictionary):
    s = make(make_settings, lettered_dictionary)
    assert s.scrub("KX 4455667, 12345678", "A1")[0] == "ACCT2, 12345678"
    assert approve(s) == ["12345678"]
    assert s.scrub("KX 4455667, 12345678", "A1")[0] == "ACCT2, ACCT3"
    assert s.scrub("Account AB1234567, 078-05-1120", "A2")[0] == "Account AB1234567, XXX-XX-XXXX"


# Scenario: a known lettered account followed by another lettered value with
# only a space between them (no account keyword), then a full list including
# digit accounts after the known one.
# Protects: a space alone does not extend an unlabelled account into a list;
# a comma or account keyword still does.
# A failure means unrelated codes next to a known lettered account are called
# likely accounts.
def test_space_does_not_extend_lettered_list(make_settings, tmp_path):
    path = write_dictionary(tmp_path / "accounts.xlsx",
                            [("AB7654321", "ACCT1")])
    s = make(make_settings, path, with_letters="keyword")
    # AB7654321 is known; CD7654321 follows with only a space: not in a list.
    out_space, _ = s.scrub("Paid AB7654321 CD7654321", "A1")
    assert "ACCT1" in out_space      # the known account is replaced
    assert "CD7654321" in out_space  # the unknown one is not
    # AB7654321 is known; comma then digit accounts complete the list.
    # 77001133 follows with a comma (real separator), 88001133 follows with a
    # space but chain_context is True from the keyword "Accounts:".
    assert approve(s) == []  # CD7654321 is only listed as unsure
    out_list, _ = s.scrub("Accounts: AB7654321, 77001133 88001133", "A2")
    assert "AB7654321" not in out_list  # known lettered replaced
    assert approve(s) == ["77001133", "88001133"]  # listed as part of the list
    out_list, _ = s.scrub("Accounts: AB7654321, 77001133 88001133", "A2")
    assert out_list == "Accounts: ACCT1, ACCT2 ACCT3"


# Scenario: a dictionary with an older-style ID, whose table refuses to be
# searched value by value; then a new account is added.
# Protects: is_id() looks IDs up directly, so its speed doesn't depend on the
# size of the dictionary, and it knows the IDs from the file.
# A failure means files full of codes with letters (invoice numbers) get
# slower and slower as the dictionary grows, or an ID is scrubbed again.
def test_is_id_does_not_search_the_whole_dictionary(tmp_path):
    class NoSearch(dict):
        """A lookup table that fails if its values are searched."""

        def values(self):
            raise AssertionError("searched every ID")

    dictionary = AccountDictionary.load(
        write_dictionary(tmp_path / "accounts.xlsx", [("000012345", "CUST-17")]))
    dictionary._ids_by_key = NoSearch(dictionary._ids_by_key)
    assert dictionary.is_id("CUST-17") and not dictionary.is_id("INV1000001")
    new_id, _ = dictionary.id_for("87654321")
    assert dictionary.is_id(new_id)


# Scenario: lettered accounts found by column, keyword and list, plus a value
# listed only because it is beside a known account; each Finding carries the
# matching reason.
# Protects: suspects.py can group each finding correctly by its reason, so the
# user sees "in an account column" rather than a generic description.
# A failure means every suspect is shown as "unlabelled" or no group at all.
def test_lettered_reasons():
    def reasons_found_and_review(text, policy="review", column=False):
        found, review = find_lettered_accounts(
            text, keywords=KEYWORDS, exclude=EXCLUDE, min_digits=6, max_digits=17,
            is_known=lambda t: account_key(t) in KNOWN,
            is_id=looks_like_new_id,
            policy=policy, column_is_account_number=column)
        return [f.reason for f in found], [r.reason for r in review]

    # In an account-number column.
    assert reasons_found_and_review("AB1234567", column=True)[0] == ["column"]
    # After a keyword: keyword mode gives found, review mode gives review.
    assert reasons_found_and_review("Account AB1234567", policy="keyword")[0] == ["label"]
    assert reasons_found_and_review("Account AB1234567", policy="review")[1] == ["label"]
    # In a list (second item): list reason.
    found_r, _ = reasons_found_and_review("Account AB1234567, CD7654321", policy="keyword")
    assert found_r == ["label", "list"]
    # Beside a known account with only blanks (no keyword or list): beside reason.
    # KX4455667 is in KNOWN, so it is a known account; AB1234567 follows it.
    _, rev = reasons_found_and_review("KX4455667 AB1234567")
    assert rev == ["beside"]
