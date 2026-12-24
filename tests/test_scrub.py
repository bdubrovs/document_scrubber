"""
WHAT IS UNDER TEST
    scrubber/scrub.py: TextScrubber (priority between rules, splicing,
    Replacement records) and the mask_account / mask_ssn helpers.

HOW IT WORKS
    Uses make_settings and the sample dictionary from conftest.py. Text in,
    text and records out; no document files.
"""

from __future__ import annotations

import pytest

from scrubber.dictionary import AccountDictionary
from scrubber.scrub import ColumnCell, TextScrubber, mask_account, mask_ssn
from tests.conftest import approve, write_dictionary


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
