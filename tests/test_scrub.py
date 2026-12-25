"""
WHAT IS UNDER TEST
    scrubber/scrub.py: TextScrubber (priority between rules, splicing,
    Replacement records) and the mask_account / mask_ssn helpers.

HOW IT WORKS
    Uses make_settings and the sample dictionary from conftest.py. Text in,
    text and records out; no document files.
"""

from __future__ import annotations

import itertools
import re

import pytest

from scrubber.dictionary import AccountDictionary
from scrubber.scrub import ColumnCell, TextScrubber, mask_account, mask_ssn
from scrubber.suspects import NO_ID_REASONS
from tests.conftest import approve, write_dictionary

CONFIRMED = frozenset({"078051120"})


@pytest.fixture
def scrubber(make_settings, dictionary_path):
    return TextScrubber(make_settings(), AccountDictionary.load(dictionary_path))


# Scenario: a sentence holding an SSN, a known account and a new account.
# Protects: the SSN and the known account are replaced, everything else is
# kept, and the new account is listed with its reason.
# A failure means wrong replacements, damaged surrounding text, or an account
# left readable without a word.
def test_mixed_text(scrubber):
    text = "SSN 078-05-1120, acct 000012345, account 87654321 (call 555-123-4567)."
    out, records = scrubber.scrub(text, "p1")
    assert out == "SSN XXX-XX-XXXX, acct ACCT1, account 87654321 (call 555-123-4567)."
    assert [(r.kind, r.original, r.replacement) for r in records] == [
        ("ssn", "078-05-1120", "XXX-XX-XXXX"), ("account", "000012345", "ACCT1")]
    assert [(s.original, s.reason) for s in scrubber.take_suspects()] == [("87654321", "label")]
    assert all(r.location == "p1" for r in records)


# Scenario: text with nothing sensitive, and empty text.
# Protects: such text comes back identical with no records.
# A failure means harmless text is altered.
@pytest.mark.parametrize("text", ["", "Nothing here. Call 555-123-4567 on 2024-01-15."])
def test_clean_text_unchanged(scrubber, text):
    assert scrubber.scrub(text, "x") == (text, [])


# Scenario: scrub the scrubbed output again.
# Protects: replacements never look like originals (idempotence).
# A failure means re-running the tool keeps changing files.
def test_idempotent(scrubber):
    once, _ = scrubber.scrub("SSN 123456789 acct 87654321 acct 12345", "x")
    twice, records = scrubber.scrub(once, "x")
    assert twice == once and records == []


# Scenario: a known account number that also looks like an SSN next to "SSN".
# Protects: the documented priority: dictionary beats plain SSN.
# A failure means known accounts are reported as SSNs.
def test_dictionary_beats_bare_ssn(make_settings, tmp_path):
    from tests.conftest import write_dictionary
    path = write_dictionary(tmp_path / "d2.xlsx", [("123456789", "ACCT1")])
    s = TextScrubber(make_settings(dictionary=path), AccountDictionary.load(path))
    out, records = s.scrub("SSN 123456789", "x")
    assert out == "SSN ACCT1" and records[0].kind == "account"


# Scenario: account keyword and SSN keyword both before a 9-digit number.
# Protects: a plain SSN beats a NEW account number.
# A failure means an SSN stays readable, listed as an account.
def test_bare_ssn_beats_new_account(scrubber):
    out, records = scrubber.scrub("Account holder SSN 123456789", "x")
    assert out == "Account holder SSN XXX-XX-XXXX"
    assert scrubber.take_suspects() == []


# Scenario: column headers.
# Protects: header hints mark plain cell values: a new account is left and
# listed as one in a column, an SSN is replaced; exclude words cancel.
# A failure means spreadsheet columns are missed or wrongly scrubbed.
def test_column_headers(scrubber):
    assert scrubber.scrub("87654321", "x", column_header="Account Number") == ("87654321", [])
    assert [(s.original, s.reason) for s in scrubber.take_suspects()] == [("87654321", "column")]
    assert scrubber.scrub("123456789", "x", column_header="SSN")[0] == "XXX-XX-XXXX"
    assert scrubber.scrub("5551234567", "x", column_header="Account Phone")[0] == "5551234567"
    assert scrubber.scrub("76543210", "x", column_header="Order")[0] == "76543210"


# Scenario: last3 mode.
# Protects: accounts in the dictionary keep only their last 3 digits; any
# other is left and listed; the dictionary isn't changed, and scrubbing the
# result again changes nothing, though a kept "345" is how 000000345 can be
# written.
# A failure means last3 mode leaks digits, masks a number nobody approved, or
# damages its own output.
def test_last3_mode(make_settings, dictionary_path):
    d = AccountDictionary.load(dictionary_path)
    s = TextScrubber(make_settings(mode="last3"), d)
    out, records = s.scrub("acct 0000-12345 and account 87654321", "x")
    assert out == "acct ****-**345 and account 87654321"
    assert [r.original for r in records] == ["0000-12345"]
    assert [x.original for x in s.take_suspects()] == ["87654321"]
    assert d.new_rows == []
    d.id_for("000000345")  # added by a person
    assert s.scrub("acct 000000345", "x")[0] == "acct ******345"
    assert s.scrub("acct ******345", "x") == ("acct ******345", [])


# Scenario: either mode without a dictionary.
# Protects: a programming mistake fails loudly instead of skipping accounts.
# A failure means accounts could pass through unscrubbed.
@pytest.mark.parametrize("mode", ["dictionary", "last3"])
def test_both_modes_require_dictionary(make_settings, mode):
    with pytest.raises(ValueError):
        TextScrubber(make_settings(mode=mode), None)


# Scenario: whole texts that are, or are not, something this tool writes, in
# dictionary mode and in last3 mode.
# Protects: is_own_replacement knows an ID, the SSN text and (last3 only) a
# masked account, and takes nothing else for one, not even text that merely
# contains one.
# A failure means a second scrub of a PDF reads its text in the wrong order.
def test_is_own_replacement(make_settings, dictionary_path, scrubber):
    last3 = TextScrubber(make_settings(mode="last3"), AccountDictionary.load(dictionary_path))
    for s in (scrubber, last3):
        assert s.is_own_replacement("ACCT4") and s.is_own_replacement("XXX-XX-XXXX")
        for other in ("Closed", "4433221100", "acct ACCT4", "", "****"):
            assert not s.is_own_replacement(other), other
    # Every mask mask_account can write around a kept part is recognised.
    for number in ("0000-12345", "87654321", "1234 5678 9012 3456", "AB-1234567"):
        assert last3.is_own_replacement(mask_account(number))
    assert not scrubber.is_own_replacement("****-**345")  # not ours in this mode


# Scenario: masking helpers.
# Protects: masks keep separators and only the last 3 (account) or 4 (SSN)
# digits.
# A failure means the report shows more of a number than intended.
@pytest.mark.parametrize("raw, masked", [
    ("000012345", "******345"), ("0000-12345", "****-**345"), ("123", "***"), ("12", "**"),
])
def test_mask_account(raw, masked):
    assert mask_account(raw) == masked


# Scenario: SSNs masked for the report, formatted and plain.
# Protects: only the last 4 digits are ever shown.
# A failure means the report shows more of an SSN than intended.
def test_mask_ssn():
    assert mask_ssn("078-05-1120") == "***-**-1120"
    assert mask_ssn("123456789") == "***-**-6789"


# Scenario: SSNs and accounts written with non-breaking hyphens/spaces, and
# en dashes, as Word and PDFs often produce.
# Protects: look-alike separators are detected; the original characters are
# what gets reported and replaced.
# A failure means typographic variants of SSNs survive.
@pytest.mark.parametrize("text, original", [
    ("SSN 123‑45‑6789", "123‑45‑6789"),
    ("SSN 123 45 6789", "123 45 6789"),
    ("SSN 123–45–6789", "123–45–6789"),
])
def test_lookalike_separators(scrubber, text, original):
    out, records = scrubber.scrub(text, "x")
    assert out == "SSN XXX-XX-XXXX"
    assert records[0].original == original


def plan_cells(scrubber, text, headers):
    """Plan a page text with headed cells; return ([(kind, original)], listed).

    headers  {cell text: heading above it}; each cell text is in text once
    """
    cells = [ColumnCell(text.index(value), text.index(value) + len(value), header)
             for value, header in headers.items()]
    scrubber.start_suspects()
    records = [record for *_, record in scrubber.plan(text, "page 1", columns=cells)]
    return ([(r.kind, r.original) for r in records],
            [s.original for s in scrubber.take_suspects()])


# Scenario: one page text holding a labelled account, a known account, a new
# account and a plain SSN; headings are known for the last two cells only.
# Protects: headed cells are added to what the page text already gave.
# A failure means a table on a page hides the labelled numbers around it.
def test_columns_add_to_page_findings(scrubber):
    text = "acct 87654321\nPaid 000012345\nNotes 66001122 Closed 212345678"
    headers = {"66001122": "Account Number", "212345678": "SSN"}
    found, listed = plan_cells(scrubber, text, headers)
    assert found == [("account", "000012345"), ("ssn", "212345678")]
    assert listed == ["87654321", "66001122"]
    for number in listed:
        scrubber.dictionary.id_for(number)  # approved
    found, review = plan_cells(scrubber, text, headers)
    assert found == [("account", "87654321"), ("account", "000012345"),
                     ("account", "66001122"), ("ssn", "212345678")]
    assert review == []


# Scenario: the page text and the heading above a cell disagree on its kind:
# "Account" is the nearest word, "SSN" is the heading.
# Protects: the heading wins for a new number; a known account stays one.
# A failure means an SSN stays readable, listed as an account.
def test_column_decides_kind(scrubber):
    assert plan_cells(scrubber, "Account 212345678", {"212345678": "SSN"}) == (
        [("ssn", "212345678")], [])
    assert plan_cells(scrubber, "Paid 000012345", {"000012345": "SSN"})[0] == [("account", "000012345")]


# Scenario: a phone number, a ZIP+4 and a dashed date under "Account Number".
# Protects: phone- and ZIP-shaped values are listed for a person to check;
# a date is not replaced.
# A failure means look-alikes in a mixed column get account IDs.
def test_column_look_alikes(scrubber):
    for value in ("555-123-4567", "12345-6789"):
        assert plan_cells(scrubber, f"Note {value}", {value: "Account Number"}) == ([], [value])
    assert plan_cells(scrubber, "Note 2026-01-15", {"2026-01-15": "Account Number"})[0] == []


# Scenario: a cell that is only part of a number the page text already found.
# Protects: findings never overlap; the longer one from the page stays.
# A failure means a number is replaced twice, or half of it is left.
def test_column_never_cuts_a_finding(scrubber):
    text = "Account 1234 5678 9012 3456"
    assert plan_cells(scrubber, text, {"5678 9012": "Account Number"}) == ([], ["1234 5678 9012 3456"])
    scrubber.dictionary.id_for("1234567890123456")  # approved
    assert plan_cells(scrubber, text, {"5678 9012": "Account Number"}) == (
        [("account", "1234 5678 9012 3456")], [])


# Scenario: two numbers after "Account", in one cell and in two.
# Protects: a space between two cells of a row doesn't make a list, for
# digits-only numbers and ones with letters; within a cell it still does.
# A failure means the order number next to an account is called a likely one.
@pytest.mark.parametrize("first, second", [("66001122", "77001133"), ("AB7654321", "CD7654321")])
def test_cell_starts_end_a_list(make_settings, dictionary_path, first, second):
    text = f"Account {first} {second}"
    # No cells; a cell starting at the second number; one at the first only.
    for cell_starts, expected in (((), [first, second]),
                                  ((text.index(second),), [first]),
                                  ((text.index(first),), [first, second])):
        # A fresh dictionary each time, since approve() adds to it.
        s = TextScrubber(make_settings(with_letters="keyword"),
                         AccountDictionary.load(dictionary_path))
        assert s.plan(text, "page 1", cell_starts=cell_starts) == []
        assert approve(s) == expected


# Scenario: a spreadsheet cell or paragraph holding a known account, a space
# and another number, in both orders of labelling.
# Protects: the second number is left and listed: as unsure without a label,
# as part of the list after one.
# A failure means a number beside a known account is replaced, or a labelled
# account is listed as less likely than it is.
def test_number_beside_known_account_is_listed(scrubber):
    assert scrubber.scrub("Paid 000012345 77001133", "B2")[0] == "Paid ACCT1 77001133"
    assert [(s.original, s.reason) for s in scrubber.take_suspects()] == [("77001133", "unlabelled")]
    assert scrubber.scrub("Accounts 000012345 77001133", "B3")[0] == "Accounts ACCT1 77001133"
    assert [(s.original, s.reason) for s in scrubber.take_suspects()] == [("77001133", "list")]


# Scenario: texts that do and don't label a number written right after them.
# Protects: ends_in_label follows the same rule as finding numbers does.
# A failure means a PDF label and the number under it can be pulled apart.
def test_ends_in_label(scrubber):
    for text in ("Account Number", "Transfer to acct", "SSN:", "Social Security Number"):
        assert scrubber.ends_in_label(text), text
    for text in ("Order No", "Account holder phone", "Account 66001122", ""):
        assert not scrubber.ends_in_label(text), text


# Scenario: column-header question methods on a range of header strings.
# Protects: marks_column fires on SSN and account headers; names_number only
# fires when the header says the column holds the number itself; "Account
# Phone" is excluded; "From Account" marks a column but does not name a number.
# A failure means tables.py picks the wrong columns as candidates, missing
# accounts or scrubbing non-account columns.
def test_header_questions(scrubber):
    # marks_column: account or SSN keyword present (and no exclude word).
    assert scrubber.marks_column("Account Number") is True
    assert scrubber.marks_column("SSN") is True
    assert scrubber.marks_column("From Account") is True
    # exclude word cancels the account match.
    assert scrubber.marks_column("Account Phone") is False
    # names_number: requires SSN keyword OR account NUMBER header.
    assert scrubber.names_number("Account Number") is True
    assert scrubber.names_number("SSN") is True
    # "From Account" marks a column but has no number-header word.
    assert scrubber.names_number("From Account") is False
    assert scrubber.names_number("Account Phone") is False


# Scenario: is_replaced recognises all outputs a previous scrub could have
# written, and nothing else.
# Protects: tables.py never reads a scrubbed cell as a column label, so
# header_rows() gives the same answer for a file and its scrubbed copy.
# A failure means re-running the scrubber changes results or header detection
# breaks on previously scrubbed files.
def test_is_replaced(scrubber, make_settings, dictionary_path):
    # Dictionary IDs -- whole text or as a token.
    assert scrubber.is_replaced("ACCT4") is True
    assert scrubber.is_replaced("acct ACCT5,") is True
    # last3-mode mask contains '*'.
    assert scrubber.is_replaced("*****789") is True
    # SSN replacement appears verbatim.
    assert scrubber.is_replaced("SSN XXX-XX-XXXX") is True
    # Plain label -- none of the above.
    assert scrubber.is_replaced("Client") is False
    # When ssn_replacement IS an SSN keyword, a header saying just "SSN"
    # must NOT be classified as replaced (it is a column heading, not output).
    ssn_scrubber = TextScrubber(
        make_settings(ssn_replacement="SSN"),
        AccountDictionary.load(dictionary_path),
    )
    assert ssn_scrubber.is_replaced("SSN") is False


# ------------------------------- dictionary accounts beside other numbers
MODES = ("dictionary", "last3")


@pytest.fixture
def scrub_text(make_settings, tmp_path):
    """scrub_text(mode, text, header) -> (scrubbed text, [(suspect, reason)]).

    The dictionary holds one account of digits, one with letters, and one long
    enough to be written in four groups.
    """
    path = write_dictionary(tmp_path / "beside.xlsx", [
        ("44332211", "ACCT1"), ("AB7654321", "ACCT2"), ("8877665599", "ACCT3")])

    def run(mode, text, header=""):
        scrubber = TextScrubber(make_settings(mode=mode, dictionary=path),
                                AccountDictionary.load(path))
        out, _ = scrubber.scrub(text, "x", header)
        found = [(s.original, s.reason) for s in scrubber.take_suspects()]
        # Whatever the text, scrubbing the copy again must change nothing.
        assert scrubber.scrub(out, "x", header) == (out, [])
        return out, found

    return run


def written(mode, account_id, mask):
    """What replaces an account in this mode."""
    return account_id if mode == "dictionary" else mask


# Scenario: numbers in groups with an SSN right after them, only a space between.
# Protects: a number never runs into the SSN beside it: the dictionary account
# is replaced and a new number is listed, whichever side of the SSN it is on.
# A failure means an account stays readable without a word because its last
# group was read together with the SSN's first digits.
@pytest.mark.parametrize("mode", MODES)
def test_number_beside_an_ssn(scrub_text, mode):
    account = written(mode, "ACCT1", "**** *211")
    assert scrub_text(mode, "4433 2211 212 34 5678") == (f"{account} XXX-XX-XXXX", [])
    assert scrub_text(mode, "212 34 5678 4433 2211") == (f"XXX-XX-XXXX {account}", [])
    assert scrub_text(mode, "4433 2211 212-34-5678") == (f"{account} XXX-XX-XXXX", [])
    assert scrub_text(mode, "Account 9988 7766 212 34 5678") == (
        "Account 9988 7766 XXX-XX-XXXX", [("9988 7766", "label")])
    assert scrub_text(mode, "9988 7766 212 34 5678") == (
        "9988 7766 XXX-XX-XXXX", [("9988 7766", "unlabelled")])


# Scenario: a dictionary account followed by other groups, all separated by
# spaces and with an account word or heading before them.
# Protects: the account is replaced by itself, and the groups after it are
# judged on their own: listed when long enough to be an account.
# A failure means a labelled dictionary account stays readable because of
# the year or number printed after it.
@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("header, before", [("", "Account "), ("Account Number", "")])
def test_labelled_account_before_other_groups(scrub_text, mode, header, before):
    account = written(mode, "ACCT1", "**** *211")
    assert scrub_text(mode, before + "4433 2211 2026", header) == (f"{before}{account} 2026", [])
    assert scrub_text(mode, before + "2026 4433 2211", header) == (f"{before}2026 {account}", [])
    assert scrub_text(mode, before + "4433 2211 5566 7788", header) == (
        f"{before}{account} 5566 7788", [("5566 7788", "list")])
    # In a list too, and the longest account wins over a shorter one.
    assert scrub_text(mode, "Accounts: 99887766, 4433 2211 2026") == (
        f"Accounts: 99887766, {account} 2026", [("99887766", "label")])
    longest = written(mode, "ACCT3", "**** ***5 99")
    assert scrub_text(mode, before + "8877 6655 99", header) == (before + longest, [])


# Scenario: two dictionary accounts with only a space between, in one piece or
# in groups of 4, with no label.
# Protects: a number made of nothing but dictionary accounts needs no label.
# A failure means both accounts stay readable, read as one 16-digit number.
@pytest.mark.parametrize("mode", MODES)
def test_two_known_accounts_in_a_row(scrub_text, mode):
    grouped, plain = written(mode, "ACCT1", "**** *211"), written(mode, "ACCT1", "*****211")
    assert scrub_text(mode, "4433 2211 4433 2211") == (f"{grouped} {grouped}", [])
    assert scrub_text(mode, "44332211 44332211") == (f"{plain} {plain}", [])
    letters = written(mode, "ACCT2", "** ****321")
    assert scrub_text(mode, "AB 7654321 44332211") == (f"{letters} {plain}", [])


# Scenario: a dictionary account that is only part of something longer: a card
# number, a reference made with dashes, slashes or letters, or an amount.
# Protects: such a number is never changed, and is listed whole with the
# reason that says why, whatever stands before it.
# A failure means a different number is damaged, or an account stays readable
# without a word.
@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("text, listed", [
    ("4433 2211 5566 7788", "4433 2211 5566 7788"),      # like a card number
    ("5566 4433 2211 7788", "5566 4433 2211 7788"),
    ("Paid 4433 2211 2026", "4433 2211 2026"),           # a year after it
    ("Account 44332211-2026", "44332211-2026"),
    ("Account 4433-2211-2026", "4433-2211-2026"),
    ("ref 2026-44332211", "2026-44332211"),
    ("Account 4433 2211-2026", "4433 2211-2026"),
    ("INV-44332211", "INV-44332211"),
    ("ref 44332211/2026", "44332211/2026"),
    ("44332211,55667788", "44332211,55667788"),
    ("44332211-44332211", "44332211-44332211"),          # two of them, listed once
    ("AB 7654321-1", "AB 7654321-1"),
    ("Account AB7654321-1", "AB7654321-1"),
    ("Account XX-AB7654321", "XX-AB7654321"),
    ("paid $44332211 today", "$44332211"),               # amounts
    ("$44332211.00", "$44332211.00"),
    ("Account 44332211.50", "44332211.50"),
    ("rate 0.44332211", "0.44332211"),
    ("Stmt44332211", "Stmt44332211"),                    # glued to letters
    ("Acct44332211", "Acct44332211"),                    # the shape of our own IDs
    ("Account 44332211USD", "44332211USD"),
    ("xAB1-44332211x", "xAB1-44332211x"),
    ("AB7654321USD", "AB7654321USD"),
    ("AB-7654321USD", "AB-7654321USD"),
    ("Paid AB 7654321USD.", "AB 7654321USD"),
    ("Stmt4433 2211", "Stmt4433 2211"),
    ("4433-2211USD", "4433-2211USD"),
])
def test_account_inside_a_longer_number(scrub_text, mode, text, listed):
    assert scrub_text(mode, text) == (text, [(listed, "contains")])
    # The same when a column heading says it is an account.
    header = "Account Number"
    if " " not in listed:
        assert scrub_text(mode, text, header) == (text, [(listed, "contains")])


# Scenario: text that resembles a dictionary account inside a longer number.
# Protects: dates, thousands and digits that are no whole groups are neither
# changed nor listed as holding an account; a lone dash before one is no part.
# A failure means the list fills with false alarms.
def test_not_an_account_inside(make_settings, tmp_path, scrub_text):
    for text in ("$44,332,211", "INV443322110", "443322110", "4 4332211", "CAB7654321", "AB76543210"):
        out, found = scrub_text("dictionary", text)
        assert out == text and "contains" not in [reason for _, reason in found], text
    assert scrub_text("dictionary", "-44332211") == ("-ACCT1", [])
    # A 6-digit account that reads like the start of a date, and a ZIP code
    # after a quantity that equal one without its leading zeros.
    path = write_dictionary(tmp_path / "short.xlsx", [("202401", "ACCT1"), ("000012345", "ACCT2")])
    scrubber = TextScrubber(make_settings(dictionary=path), AccountDictionary.load(path))
    assert scrubber.scrub("2024-01-15, 0 12345", "x") == ("2024-01-15, 0 12345", [])
    assert scrubber.take_suspects() == []


# Scenario: a PDF table cell under "Account Number" holds a dictionary account,
# and the next cell's number was read as part of it.
# Protects: what the cell shows wins, so the account is replaced.
# A failure means it stays readable, listed as part of a longer number.
def test_known_account_in_a_cell_beats_the_page_text(make_settings, tmp_path):
    path = write_dictionary(tmp_path / "cell.xlsx", [("44332211", "ACCT1")])
    scrubber = TextScrubber(make_settings(dictionary=path), AccountDictionary.load(path))
    text = "4433 2211 5566 7788"
    assert scrubber.plan(text, "page 1") == []
    assert [s.reason for s in scrubber.take_suspects()] == ["contains"]
    planned = scrubber.plan(text, "page 1", columns=[ColumnCell(0, 9, "Account Number")])
    assert [(start, end, new) for start, end, new, _ in planned] == [(0, 9, "ACCT1")]
    assert [s.original for s in scrubber.take_suspects()] == ["5566 7788"]


# Scenario: dictionary accounts joined to other words, or written, with
# underscores.
# Protects: they are replaced in a text as they are in a file name.
# A failure means "ref_44332211" stays readable without a word.
@pytest.mark.parametrize("mode", MODES)
def test_known_account_beside_an_underscore(scrub_text, mode):
    digits, letters = written(mode, "ACCT1", "*****211"), written(mode, "ACCT2", "**_****321")
    assert scrub_text(mode, "ref_44332211") == (f"ref_{digits}", [])
    assert scrub_text(mode, "x_44332211_y") == (f"x_{digits}_y", [])
    assert scrub_text(mode, "AB_7654321") == (letters, [])
    assert scrub_text(mode, "Account AB_7654321") == (f"Account {letters}", [])
    assert scrub_text(mode, "4433_2211") == (written(mode, "ACCT1", "****_*211"), [])
    # Part of a longer number: listed, as with any other separator.
    assert scrub_text(mode, "4433_2211_2026") == ("4433_2211_2026", [("4433_2211_2026", "contains")])
    assert scrub_text(mode, "x_44332211-1") == ("x_44332211-1", [("44332211-1", "contains")])


# Scenario: numbers that are not in the dictionary beside underscores.
# Protects: they are listed and never replaced, each by itself: an
# underscore neither makes one number of two nor continues a list. Two short
# parts after an account word are listed together, with no ID.
# A failure means a made-up number is offered for the dictionary.
@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("text, listed", [
    ("Account_87654321", [("87654321", "label")]),
    ("Account 87654321_99887766", [("87654321", "label"), ("99887766", "unlabelled")]),
    ("order_87654321", [("87654321", "unlabelled")]),
    ("Account 8765_4321", [("8765_4321", "unclear")]),
    ("batch 8765_4321", []),
    ("batch_212345678", [("212345678", "nine_digits")]),
])
def test_new_number_beside_an_underscore(scrub_text, mode, text, listed):
    assert scrub_text(mode, text) == (text, listed)


# Scenario: a labelled new number with a few capitals before it, which may or
# may not belong to the account; and the same with ordinary short words.
# Protects: the digits are listed with a reason that says so. With an
# account word or heading right before them elsewhere, that reason wins.
# A failure means the owner approves 9988776 when the account is XY9988776.
def test_letters_before_a_new_number(scrub_text):
    for text in ("Account XY 9988776", "Account XY_9988776"):
        assert ("9988776", "after_letters") in scrub_text("dictionary", text)[1], text
    assert scrub_text("dictionary", "XY 9988776", "Account Number")[1] == [
        ("9988776", "after_letters")]
    for text in ("ACCT NO 9988776", "ACCOUNT ID 9988776", "A/C 9988776", "Account for 9988776",
                 "ACCOUNTS 87654321 AND 9988776"):
        assert ("9988776", "after_letters") not in scrub_text("dictionary", text)[1], text
        assert "9988776" in [number for number, _ in scrub_text("dictionary", text)[1]], text
    assert scrub_text("dictionary", "Account XY 9988776. Account 9988776")[1] == [
        ("9988776", "label")]
    # Without a label: unsure as before, but with no ID either.
    for text, reason in (("XY 9988776", "unlabelled_letters"), ("XY_9988776", "unlabelled_letters"),
                         ("NR 9988776", "unlabelled"), ("xy 9988776", "unlabelled"),
                         ("order 9988776", "unlabelled")):
        assert scrub_text("dictionary", text)[1] == [("9988776", reason)], text
    assert {"after_letters", "unlabelled_letters"} <= set(NO_ID_REASONS)


# Scenario: a number longer than any account, after an account word, under an
# account heading, in a cell of a PDF table under one, and with no label.
# Protects: the reason never says "no label" when there is one; it stays listed
# as unsure, also with review_numbers off.
# A failure means the owner is told something the document contradicts.
def test_labelled_number_too_long_for_an_account(make_settings, scrub_text, scrubber):
    number = "123456789012345678"
    assert scrub_text("dictionary", f"Account {number}") == (
        f"Account {number}", [(number, "too_long")])
    assert scrub_text("dictionary", number, "Account Number")[1] == [(number, "too_long")]
    assert scrub_text("dictionary", number)[1] == [(number, "unlabelled")]
    scrubber.plan(f"Note {number}", "page 1", columns=[ColumnCell(5, 23, "Account Number")])
    assert [s.reason for s in scrubber.take_suspects()] == ["too_long"]
    scrubber = TextScrubber(make_settings(review_numbers=False), scrubber.dictionary)
    scrubber.scrub(f"Account {number}, order 99887766", "x")
    assert [s.original for s in scrubber.take_suspects()] == [number]


# Scenario: "_" with a short group on its other side, and a dictionary account in
# groups after or before that group.
# Protects: the group belongs to the word, so the account is replaced; a
# card-like number after "_" is still left as it is and listed.
# A failure means "ref_2026 4433 2211" keeps the account readable.
@pytest.mark.parametrize("mode", MODES)
def test_group_that_belongs_to_a_word(scrub_text, mode):
    account = written(mode, "ACCT1", "**** *211")
    assert scrub_text(mode, "ref_2026 4433 2211") == (f"ref_2026 {account}", [])
    assert scrub_text(mode, "4433 2211 2026_x") == (f"{account} 2026_x", [])
    assert scrub_text(mode, "card_4433 2211 5566 7788") == (
        "card_4433 2211 5566 7788", [("4433 2211 5566 7788", "contains")])


# Scenario: an account beside an amount or beside another number in dashes.
# Protects: what stands beside the account hides neither of them.
# A failure means one of the two numbers is neither replaced nor listed.
def test_neighbours_of_a_known_account_stay_visible(scrub_text):
    assert scrub_text("dictionary", "$1,250.00-44332211")[1] == [
        ("$1,250.00-44332211", "contains")]
    assert scrub_text("dictionary", "5566-7788 4433 2211/x")[1] == [
        ("5566-7788", "unlabelled"), ("4433 2211/x", "contains")]


# Scenario: PDF table cells whose text touches what stands in the next cell,
# read on the page as one longer number holding a dictionary account.
# Protects: an SSN or account that a cell shows is replaced, and what is left
# of the longer number is still replaced or listed.
# A failure means an SSN under its own heading stays readable, or an account is
# neither replaced nor listed.
def test_cells_inside_a_longer_number(make_settings, tmp_path):
    path = write_dictionary(tmp_path / "cells.xlsx", [("44332211", "ACCT1"), ("KX4455667", "ACCT2")])
    scrubber = TextScrubber(make_settings(dictionary=path), AccountDictionary.load(path))

    def replaced(text, *columns):
        """What is replaced in text, with these cells."""
        return [text[start:end] for start, end, *_ in scrubber.plan(text, "page 1", columns=columns)]

    assert replaced("4433-2211-212-34-5678", ColumnCell(10, 21, "SSN")) == ["4433-2211", "212-34-5678"]
    text = "KX4455667-44332211 99887766-1"
    assert replaced(text, ColumnCell(0, 9, "Account Number"),
                    ColumnCell(19, 29, "Account Number")) == ["KX4455667", "44332211"]
    assert [s.original for s in scrubber.take_suspects()] == ["99887766-1"]


# Scenario: dictionary IDs in several parts, one of them long digits or a code;
# texts and file names are scrubbed, then scrubbed again.
# Protects: no part of an ID is suspected, alone, joined to other words, in a
# list or under a heading; the same digits outside an ID still are.
# A failure means the owner is asked to add the tool's own IDs as accounts.
def test_parts_of_an_id_are_not_suspected(make_settings, tmp_path):
    path = write_dictionary(tmp_path / "ids.xlsx", [
        ("44332211", "CUST_170012"), ("55443322", "Client 170013"), ("66554433", "X_AB170014"),
        ("170015", "ACC170099"), ("170099", "ACCT170015")])
    scrubber = TextScrubber(make_settings(dictionary=path), AccountDictionary.load(path))
    # The last two IDs hold the digits of each other's account.
    for number, new_id in (("170015", "ACC170099"), ("170099", "ACCT170015"),
                           ("44332211", "CUST_170012"), ("55443322", "Client 170013"),
                           ("66554433", "X_AB170014")):
        for text in ("Account {}", "{}", "ref_{}_x", "Accounts: {}, {}", "({})"):
            for header in ("", "Account Number"):
                once, _ = scrubber.scrub(text.replace("{}", number), "x", header)
                assert once == text.replace("{}", new_id)
                scrubber.start_suspects()
                assert scrubber.scrub(once, "x", header) == (once, [])
                assert scrubber.take_suspects() == [], (once, header)
        for name in (f"Acct_{new_id}", new_id, f"{new_id}_2026"):
            assert scrubber.plan_name(name, "file name") == [] and scrubber.take_suspects() == [], name
    for text in ("Account 170012", "Account XCUST_170012", "Account CUST_170012-5", "Account CUST_1700129"):
        scrubber.scrub(text, "x")
        assert len(scrubber.take_suspects()) == 1, text


# Scenario: an account that is also the ID of another account, after a dash and
# in a PDF table cell.
# Protects: a dictionary account is replaced, whatever else its digits are.
# A failure means it stays readable and is on no list.
def test_an_account_that_is_also_an_id(make_settings, tmp_path):
    path = write_dictionary(tmp_path / "ids.xlsx", [("44332211", "ACCT1"), ("55443322", "44332211")])
    scrubber = TextScrubber(make_settings(dictionary=path), AccountDictionary.load(path))
    assert scrubber.scrub("paid -44332211 today", "x")[0] == "paid -ACCT1 today"
    planned = scrubber.plan("-44332211", "x", columns=[ColumnCell(0, 9, "Account Number")])
    assert [new for _, _, new, _ in planned] == ["ACCT1"]


# Scenario: a PDF page where a table cell takes over a number, beside an ID that
# holds the digits of another account.
# Protects: IDs are left out of the second look at the page too.
# A failure means the owner is asked about the tool's own IDs.
def test_no_id_listed_beside_a_table_cell(make_settings, tmp_path):
    path = write_dictionary(tmp_path / "ids.xlsx", [("170015", "ACCT1"), ("44332211", "ACC170015")])
    scrubber = TextScrubber(make_settings(dictionary=path), AccountDictionary.load(path))
    text = "44332211-2026 ACC170015"
    planned = scrubber.plan(text, "page 1", columns=[ColumnCell(0, 8, "Account Number")])
    assert [new for _, _, new, _ in planned] == ["ACC170015"]
    assert scrubber.take_suspects() == []


# Every dash a document may hold: hyphen, non-breaking hyphen, en and em dash, bar.
DASHES = "-\u2011\u2013\u2014\u2015"


# Scenario: an SSN and a dictionary account with a dash beside them that is
# punctuation: at the end, before a space, before the number, and for long
# dashes also right against a word.
# Protects: the number is replaced and the dash stays; a second scrub changes nothing.
# A failure means an SSN stays readable because of a dash, and nobody is told.
@pytest.mark.parametrize("number, new", [
    ("123-45-6789", "XXX-XX-XXXX"), ("123\u201345\u20136789", "XXX-XX-XXXX"),
    ("123 45 6789", "XXX-XX-XXXX"), ("123456789", "XXX-XX-XXXX"),
    ("44332211", "ACCT1"), ("4433-2211", "ACCT1"), ("AB-7654321", "ACCT2"), ("AB\u20147654321", "ACCT2")])
def test_dash_as_punctuation(scrub_text, number, new):
    label = "SSN" if new.startswith("X") else "Account"
    texts = [text.replace("-", dash) for dash in DASHES
             for text in ("{} {}-", "{} {}- x", "{}: -{}", "{} -{}-", "{} {}--on file")]
    texts += [text.replace("-", dash) for dash in DASHES[2:]
              for text in ("{} {}-on file", "{} {}-PAID", "{}-{}")]
    for text in texts:
        assert scrub_text("dictionary", text.format(label, number)) == (text.format(label, new), []), text
        assert scrub_text("dictionary", text.format(label, new)) == (text.format(label, new), []), text


# Scenario: new account numbers beside such dashes, and codes whose dashes
# belong to them.
# Protects: the number alone is listed, never with the word after it; a real code
# is listed whole; letters before a long dash give no ID, as before a space.
# A failure means the owner is asked to approve an account that doesn't exist.
def test_new_account_beside_a_dash(scrub_text):
    for text in ("{}- closed", "{}\u2014transferred", "{}\u2014paid", "{}\u2013on file", "-{}", "{}-"):
        for number in ("87654321", "8765-4321", "CD-7654321", "12-AB-34567"):
            out, listed = scrub_text("dictionary", f"Account {text.format(number)}")
            assert (out, listed) == (f"Account {text.format(number)}", [(number, "label")]), text
    assert scrub_text("dictionary", "Account XY\u20149988776")[1] == [("9988776", "after_letters")]
    # An ordinary hyphen between a known number and a word may join them.
    assert scrub_text("dictionary", "Account 44332211-closed")[1] == [("44332211-closed", "contains")]


# Scenario: an SSN's shape inside something longer, and 9 digits joined to more
# with an SSN label before or in them.
# Protects: the whole is left as it is and listed as a possible SSN, also after
# an account word. Without a label, 9 digits in a code mean nothing, and an area
# that can't be an SSN isn't one.
# A failure means a readable SSN that nobody hears about.
def test_ssn_inside_a_longer_number(scrub_text, make_settings, tmp_path):
    for text, listed in (
            ("SSN 123-45-6789-01", "123-45-6789-01"), ("9-123-45-6789", "9-123-45-6789"),
            ("ID-123-45-6789", "ID-123-45-6789"), ("SSN-123-45-6789", "SSN-123-45-6789"),
            ("Account 123-45-6789-01", "123-45-6789-01"),
            ("x123-45-6789", "x123-45-6789"), ("SSN 123\u201345\u20136789\u201301", "123\u201345\u20136789\u201301"),
            ("SSN 123456789-01", "123456789-01"), ("SSN123456789", "SSN123456789"),
            ("SSN-123456789", "SSN-123456789"), ("123-45-6789-234-56-7890", "123-45-6789-234-56-7890")):
        assert scrub_text("dictionary", text) == (text, [(listed, "ssn_inside")]), text
    # A slash ends an SSN.
    assert scrub_text("dictionary", "SSN 123-45-6789/2") == ("SSN XXX-XX-XXXX/2", [])
    # A dictionary account beside it is the better reason.
    assert scrub_text("dictionary", "44332211-123-45-6789")[1] == [("44332211-123-45-6789", "contains")]
    # What shares characters with it is listed in the same entry, all of it.
    # Digits joined in front of the label change nothing.
    text = "CD8800113SSN212345678"
    assert scrub_text("dictionary", text) == (text, [(text, "ssn_inside")])
    text = "0044332211-212 34 5678"
    assert scrub_text("dictionary", text) == (text, [(text, "contains")])
    path = write_dictionary(tmp_path / "cell.xlsx", [("44332211", "ACCT1")])
    scrubber = TextScrubber(make_settings(dictionary=path), AccountDictionary.load(path))
    text = "9988 7766 5-212-34-5678"
    assert scrubber.plan(text, "page 1", columns=[ColumnCell(0, 11, "Account Number")]) == []
    assert [(s.original, s.reason) for s in scrubber.take_suspects()] == [(text, "ssn_inside")]
    # The same when a cell under an SSN heading ends in the longer number.
    text = "4111 1111 1111 1111,212-34-5678-01"
    assert scrubber.plan(text, "page 1", columns=[ColumnCell(0, 19, "SSN")]) == []
    assert [s.original for s in scrubber.take_suspects()] == [text]
    # Joined only to a cell's account that is replaced: listed by itself, but the
    # safety check goes on looking for it.
    planned = scrubber.plan("44332211-212-34-5678", "page 1", columns=[ColumnCell(0, 8, "Account Number")])
    assert [new for _, _, new, _ in planned] == ["ACCT1"] and scrubber.left_ssns == set()
    assert [(s.original, s.reason) for s in scrubber.take_suspects()] == [("212-34-5678", "ssn_inside")]
    for text in ("AB123456789", "ID-000-12-3456", "1123-45-6789"):
        assert "ssn_inside" not in [reason for _, reason in scrub_text("dictionary", text)[1]], text


# Scenario: numbers under an SSN heading, as a cell or a cell on a PDF page: 9
# digits that lost one or two zeros, and ones that can't be an SSN.
# Protects: the first are replaced, the second listed as possible SSNs with no
# ID, whatever review_numbers says. Without that heading nothing changes, and a
# dictionary account or other text in the cell is not taken for an SSN.
# A failure means an SSN from a spreadsheet stays readable, or the owner is
# invited to add it to the dictionary.
def test_ssn_column(scrub_text, make_settings, tmp_path):
    for value, new in (("78051120", "XXX-XX-XXXX"), (" 1234567 ", " XXX-XX-XXXX "),
                       ("44332211", "ACCT1"), ("n/a", "n/a"), ("6789", "6789"), ("2024-01-15", "2024-01-15"),
                       ("01/15/2024", "01/15/2024")):
        assert scrub_text("dictionary", value, "SSN") == (new, []), value
    for value in ("12003456", "666-12-3456", "123-45-678", "12345678901", "123 45 678"):
        assert scrub_text("dictionary", value, "Client SSN") == (value, [(value, "ssn_label")]), value
    assert scrub_text("dictionary", "78051120")[1] == [("78051120", "unlabelled")]
    assert scrub_text("dictionary", "SSN 78051120") == ("SSN 78051120", [("78051120", "ssn_label")])
    assert scrub_text("dictionary", "call 5512345 now", "SSN") == (
        "call 5512345 now", [("5512345", "ssn_label")])
    path = write_dictionary(tmp_path / "page.xlsx", [("44332211", "ACCT1")])
    scrubber = TextScrubber(make_settings(dictionary=path, review_numbers=False), AccountDictionary.load(path))
    planned = scrubber.plan("78051120 666-12-3456 5551234", "page 1", columns=[
        ColumnCell(0, 8, "SSN"), ColumnCell(9, 20, "SSN"), ColumnCell(21, 28, "Order")])
    assert [new for _, _, new, _ in planned] == ["XXX-XX-XXXX"]
    assert [(s.original, s.reason) for s in scrubber.take_suspects()] == [("666-12-3456", "ssn_label")]


# Scenario: labelled account numbers with a slash, and codes with letters longer
# than an account usually is: after a word, under a heading and in a list.
# Protects: each is listed, with no ID for a slash, as the setting for letters
# allows. Dates, unlabelled ones and our own IDs are not.
# A failure means a labelled account stays readable and nobody is told.
def test_labelled_codes_are_listed(scrub_text, make_settings, tmp_path):
    iban = "DE89370400440532013000"
    for text, header, listed in (
            ("Account 87654321/01", "", [("87654321/01", "unclear")]),
            ("87654321/01", "Account Number", [("87654321/01", "unclear")]),
            ("Account 87654321/closed", "", [("87654321", "unclear")]),
            ("Account/87654321", "", [("87654321", "unclear")]),
            ("Account CD7654321/2", "", [("CD7654321/2", "unclear")]),
            ("Accounts: 87654321/01, 87654322/02 and 87654323/03", "",
             [("87654321/01", "unclear"), ("87654322/02", "unclear"), ("87654323/03", "unclear")]),
            ("Account 44332211/01", "", [("44332211/01", "contains")]),
            (f"Account {iban}", "", [(iban, "too_long")]),
            (iban, "Account Number", [(iban, "too_long")]),
            (f"Account {iban}, {iban[:-1]}1", "", [(iban, "too_long"), (iban[:-1] + "1", "too_long")])):
        assert scrub_text("dictionary", text, header) == (text, listed), text
    for text in ("Account opened 01/15/2024", "Account 2024/01/15", "Account 12/2024",
                 "Account 2024/2025", "Account 01/01/2024-01/31/2024", "Account 15/Jan/2024",
                 "Account n/a", "see 87654321/01", iban, "phone 87654321/01"):
        assert scrub_text("dictionary", text) == (text, []), text
        if text.startswith("Account"):
            assert scrub_text("dictionary", text.split(" ")[-1], "Account Number")[1] == [], text
    path = write_dictionary(tmp_path / "long.xlsx", [("44332211", "CUSTOMER_00001700123"), ("55443322", "C/170012")])
    for policy, words, headed in (("off", 0, 0), ("column", 0, 1), ("review", 1, 1)):
        scrubber = TextScrubber(make_settings(dictionary=path, with_letters=policy), AccountDictionary.load(path))
        for text, header, count in ((f"Account {iban}", "", words), (iban, "Account Number", headed),
                                    ("Account CUSTOMER_00001700123, C/170012", "", 0)):
            scrubber.scrub(text, "x", header)
            assert len(scrubber.take_suspects()) == count, (policy, text)


# What can stand beside a number or between its groups. Not "," between groups
# of three (a thousands separator), nor what ends a sentence or a list entry.
_SIGNS = ["-", "\u2013", "\u2014", "\u2212", "_", "/", "\\", ".", ":", "(", ")", "[", "]", "#", "*", "|",
          "'", "+", "=", "~", "%", "\u2022", "\u200b", "\u2009", "\u00a0", " ", "  ", " - ", " / ", " . ", ") ", " ("]


# Scenario: an account word or "SSN", then a number with any sign beside it or
# between its groups; the account new or in the dictionary.
# Protects: it is replaced or listed, all of it as one entry; a new account is
# never replaced; listed forms the tool can't be sure of have no ID; a second
# scrub changes nothing.
# A failure means a labelled number stays readable and nobody is told.
@pytest.mark.parametrize("sign", _SIGNS)
def test_no_labelled_number_is_silent(scrub_text, sign):
    for label, number, cuts in (("Account ", "87654321", (4,)), ("Account ", "87654321", (2, 5)),
                                ("Account ", "44332211", (3, 6)), ("SSN: ", "123456789", (3, 5)),
                                ("SSN ", "912345678", (3, 6)), ("SSN ", "123456789", (5,))):
        edges = [0, *cuts, len(number)]
        spread = sign.join(number[a:b] for a, b in zip(edges, edges[1:]))
        for text in (label + spread, f"{label}{spread} closed", f"{label}{sign}{number}",
                     f"{label}{number}{sign}", f"{label}{number}{sign}x", f"{label}{number}{sign}01"):
            new, listed = scrub_text("dictionary", text)
            if number in re.sub(r"\D", "", new):
                assert number != "44332211" or len(listed) == 1, text
                assert any(number in re.sub(r"\D", "", found) for found, _ in listed), text
            else:
                assert number != "87654321" and listed == [], text
            assert scrub_text("dictionary", new)[0] == new, text


# Scenario: "SSN" or an account word, then its number cut in every way into 2 or
# 3 groups, with ten signs between them; new, or in the dictionary.
# Protects: what stays readable is listed whole, for the right reason and with no
# suggested ID. A new account may be listed by its first group alone if that is
# long enough by itself; one written like an amount may be left out.
# A failure means the owner is offered an ID for part of an SSN, or isn't told
# that an account from the dictionary is still readable.
@pytest.mark.parametrize("sign", [" ", "-", "\u2013", ".", "/", "_", ":", "\u00a0", " - ", ","])
def test_every_cut_is_listed_whole(scrub_text, sign):
    for label, number, reason in (("SSN ", "123456789", "ssn_label"), ("SSN: ", "123456789", "ssn_label"),
                                  ("Account ", "87654321", "unclear"), ("Account No: ", "44332211", "contains")):
        for cuts in [(a,) for a in range(1, len(number))] + list(
                itertools.combinations(range(1, len(number)), 2)):
            edges = [0, *cuts, len(number)]
            groups = [number[a:b] for a, b in zip(edges, edges[1:])]
            spread = sign.join(groups)
            new, listed = scrub_text("dictionary", f"{label}{spread} ok")
            if number not in re.sub(r"\D", "", new):
                assert number != "87654321" and listed == [], spread
            elif number != "87654321":
                assert listed == [(spread, reason)], spread
            elif re.fullmatch(r"\d{1,3}\.\d+|\d{1,3}(,\d{3})+", spread):
                assert listed == [], spread
            elif sign in "-\u2013" or sign in " \u00a0" and cuts == (4,):
                # Dashes, and blanks after four digits, are how accounts are written.
                assert [found for found, _ in listed] == [spread], spread
            elif len(groups[0]) >= 6 and sign not in "./,":
                assert listed == [(groups[0], "label")], spread
            else:
                assert listed == [(spread, "unclear")], spread
    assert {"ssn_label", "unclear", "contains"} <= set(NO_ID_REASONS)


# Scenario: groups beside good accounts, other digits, dates and SSNs.
# Protects: a whole number takes the place of its listed part, and nothing else:
# separate accounts stay separate entries, a new account right after its label
# keeps its ID, and an SSN starts no list of accounts.
# A failure means a good entry disappears, or the list names the wrong number.
@pytest.mark.parametrize("text, listed", [
    ("Account 87654321 15 items", [("87654321", "label")]),
    ("Account 1 87654321", [("1 87654321", "unclear")]),
    ("Accounts 87654321 76543210", [("87654321", "label"), ("76543210", "list")]),
    ("Account 1 87654321 76543210", [("1 87654321", "unclear"), ("76543210", "unlabelled")]),
    ("Accounts 87654321, 443322 11", [("87654321", "label"), ("443322 11", "contains")]),
    ("Account 443322 11 04 2024", [("443322 11", "contains")]),
    ("Account 443322 11/01", [("443322 11/01", "contains")]),
    ("Account 4433/2211/01", [("4433/2211/01", "contains")]),
    ("Account 12 15 2024 332211", [("332211", "unlabelled")]),
    ("Account 443.32211", [("443.32211", "contains")]),
    ("Account 123.456789", []),
    ("Account or SSN: 123456 789", [("123456 789", "ssn_label")]),
    ("Account or SSN: 87654321 15 items", [("87654321", "label")]),
    ("SSN 123456 01 15 2024", [("123456", "ssn_label")])])
def test_whole_number_and_its_neighbours(scrub_text, text, listed):
    assert scrub_text("dictionary", text)[1] == listed


# Scenario: PDF cells side by side, joined by a comma: a long code under an
# account heading, then a number in blanks under an SSN heading.
# Protects: neither cell's entry is lost to a number read across both.
# A failure means an account in a PDF table is readable and not listed.
def test_whole_number_stays_in_its_cell(make_settings, dictionary_path):
    scrubber = TextScrubber(make_settings(), AccountDictionary.load(dictionary_path))
    text = "DE89370400440532013000,5566 7788_5566 7788"
    scrubber.plan(text, "page 1", columns=[ColumnCell(0, 22, "Account Number"), ColumnCell(23, 32, "SSN")])
    assert ("DE89370400440532013000", "too_long") in [
        (s.original, s.reason) for s in scrubber.take_suspects()]


# Scenario: other numbers in a list after an SSN, alone and in a list of accounts.
# Protects: an SSN starts no list of accounts, so an amount after it is no
# likely account; a dictionary account, a possible SSN and a value with letters
# are still listed, and a list of accounts goes on after an SSN in it.
# A failure means made-up accounts on the list, or a real one left out.
@pytest.mark.parametrize("text, listed", [
    ("SSN 123-45-6789, 8765.4321", []),
    ("SSNs 123-45-6789, 987.65.4321", [("987.65.4321", "ssn_label")]),
    ("SSN 123-45-6789, 4433/2211", [("4433/2211", "contains")]),
    ("SSN 123-45-6789, CD8800113/", [("CD8800113", "beside")]),
    ("Accounts 87654321, 123-45-6789, 9988/7766", [("87654321", "label"), ("9988/7766", "unclear")])])
def test_after_an_ssn(scrub_text, text, listed):
    assert scrub_text("dictionary", text)[1] == listed


# Scenario: dates, times, phones, ZIP codes and amounts in many layouts after an
# account word or "SSN", under such headings, and after an exclude word.
# Protects: the safety net leaves them out.
# A failure means the list fills with things that are no account, so the real
# ones are missed.
@pytest.mark.parametrize("value", [
    "01/15/2024", "1/5/24", "15.01.2024", "15. 01. 2024", "2024.01.15", "01 15 2024", "12/2024", "2024/2025",
    "15/Jan/2024", "01/01/2024-01/31/2024", "01/01/2024 - 01/31/2024", "01/01-01/31/2024",
    "01/15/2024 10:30:45", "2024-01-15T10:30:45Z", "10:30:45", "555.123.4567", "(555) 123-4567",
    "(555)-123-4567", "+1 555 123 4567", "1,234,567.89", "$1234567", "$ 1234567.89", "1234567.89 \u20ac",
    "1234.56", "12.3456%", "*****211", "****-**211"])
def test_net_leaves_the_rest(scrub_text, value):
    for label in ("Account ", "Account opened ", "SSN "):
        assert scrub_text("dictionary", f"{label}{value}") == (f"{label}{value}", [])
    assert scrub_text("dictionary", value, "Account Type")[0] == value


# Scenario: the same odd layouts with no label, after an exclude word, across
# two cells of a PDF table row, and two numbers joined by a comma.
# Protects: only labelled numbers are listed by the net, within one cell, and two
# long numbers are two entries.
# A failure means made-up numbers on the list, or two accounts read as one.
def test_net_limits(scrub_text, make_settings, tmp_path):
    for text in ("see 8765_4321", "Account phone 8765.4321", "SSN date 1234.56789", "Account 12, 345, 678",
                 "Account 12. 345678"):
        assert "unclear" not in str(scrub_text("dictionary", text)[1]) or text.endswith("345678"), text
    assert scrub_text("dictionary", "Account 87654321,99887766")[1] == [
        ("87654321", "unclear"), ("99887766", "unclear")]
    assert scrub_text("dictionary", "Accounts 87654321/1, 99887766/2 and 1/5/2024")[1] == [
        ("87654321/1", "unclear"), ("99887766/2", "unclear")]
    # Part of it is written like a ZIP code or a phone number.
    for text in ("12345-6789-CD8800113", "CD-12345-6789/1", "12345-6789 1/2"):
        assert "12345-6789" in str(scrub_text("dictionary", f"Account {text}")[1]), text
    assert scrub_text("dictionary", "Account 44,332,211")[1] == [("44,332,211", "contains")]
    path = write_dictionary(tmp_path / "cell.xlsx", [("44332211", "ACCT1")])
    scrubber = TextScrubber(make_settings(dictionary=path), AccountDictionary.load(path))
    scrubber.plan("Account 123 456 789", "page 1", cell_starts=[12, 16])
    assert scrubber.take_suspects() == []


# Scenario: an account number with a word joined to it, and codes whose letters
# may be part of the account.
# Protects: the first is listed as unclear, so it has no suggested ID.
# A failure means "87654321paid" is offered for the dictionary.
def test_number_joined_to_a_word(scrub_text):
    for text in ("87654321-paid", "87654321paid", "paid-87654321"):
        for header, before in (("", "Account "), ("Account Number", "")):
            assert scrub_text("dictionary", before + text, header)[1] == [(text, "unclear")]
    for text in ("87654321-USD", "CD-7654321", "SAVE87654321"):
        assert scrub_text("dictionary", f"Account {text}")[1] == [(text, "label")]


# Scenario: 7 or 8 digits, and 9, under headings that name the SSN, and under
# ones that name another field too or a fact about the SSN.
# Protects: only the first replace a number that lost its zeros; under the rest
# it is listed as a possible SSN. 9 digits are replaced under both.
# A failure means a date, a phone or a new account is replaced as an SSN.
def test_short_ssn_needs_its_own_heading(scrub_text):
    for header in ("SSN", "ssn", "SSN #", "SSN No.", "Social Security Number", "Employee SSN", "Client's SSN",
                   "Co-Borrower Social Security No", "SS#", "SSN:"):
        for value in ("78051120", "5551234", "01152024"):
            assert scrub_text("dictionary", value, header) == ("XXX-XX-XXXX", []), (header, value)
    for header in ("SSN Verified Date", "SSN / Phone", "Account or SSN", "SSN Status Code", "SSN/ITIN", "No SSN",
                   "Date of SSN", "SSN Number Verified", "Name, SSN", "Social Security Benefits", "Account SSN",
                   "Last 4 SSN", "SSN 2024"):
        for value in ("78051120", "5551234", "01152024"):
            assert scrub_text("dictionary", value, header) == (value, [(value, "ssn_label")]), (header, value)
        assert scrub_text("dictionary", "212345678", header)[0] == "XXX-XX-XXXX", header
        assert scrub_text("dictionary", "44332211", header)[0] == "ACCT1", header


# Scenario: a confirmed SSN is replaced wherever its digits appear, including
# when labelled (which would also trigger bare-SSN detection without confirmed).
# The number is replaced exactly once, not twice, so the output is never
# XXX-XX-XXXXXX.
# Protects: a person's approval reaches every layout and every mode.
# A failure means the confirmed SSN stays readable, or is replaced twice.
def test_confirmed_ssn_is_replaced_once(make_settings, dictionary_path):
    replacement = "XXX-XX-XXXX"

    def make(mode):
        return TextScrubber(
            make_settings(mode=mode),
            AccountDictionary.load(dictionary_path),
            confirmed_ssns=CONFIRMED,
        )

    # Plain label: bare-SSN detection would also find it; confirmed must win.
    for mode in ("dictionary", "last3"):
        scrubber = make(mode)
        out, records = scrubber.scrub("SSN 078051120", "p1")
        assert out == f"SSN {replacement}", f"mode={mode}"
        assert len(records) == 1 and records[0].kind == "ssn", f"mode={mode}: {records}"

    # Under "SSN / Phone": names_ssn is False, so bare detection skips it.
    # Confirmed must still find and replace it.
    for mode in ("dictionary", "last3"):
        scrubber = make(mode)
        out, records = scrubber.scrub("078051120", "p1", column_header="SSN / Phone")
        assert out == replacement, f"mode={mode} (SSN/Phone heading)"
        assert records[0].kind == "ssn"

    # plan() with a column cell heading.
    for mode in ("dictionary", "last3"):
        scrubber = make(mode)
        text = "078051120"
        cell = ColumnCell(0, len(text), "SSN / Phone")
        scrubber.start_suspects()
        records = [rec for *_, rec in scrubber.plan(text, "p1", columns=[cell])]
        # Exactly one SSN replacement.
        assert len(records) == 1 and records[0].kind == "ssn", f"mode={mode}: {records}"


# Scenario: scrubbing already-scrubbed output (with confirmed SSNs active)
# changes nothing: idempotence is preserved.
# Protects: running the tool twice doesn't add noise or fail the safety check.
# A failure means the tool modifies its own replacements on a second run.
def test_confirmed_ssn_twice_changes_nothing(make_settings, dictionary_path):
    scrubber = TextScrubber(
        make_settings(), AccountDictionary.load(dictionary_path),
        confirmed_ssns=CONFIRMED,
    )
    once, _ = scrubber.scrub("SSN 078051120", "p1")
    assert once == "SSN XXX-XX-XXXX"
    twice, records = scrubber.scrub(once, "p1")
    assert twice == once and records == []
