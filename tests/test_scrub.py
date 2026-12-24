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


@pytest.fixture
def scrubber(make_settings, dictionary_path):
    return TextScrubber(make_settings(), AccountDictionary.load(dictionary_path))


# Scenario: a sentence holding an SSN, a known account and a new account.
# Protects: all three are replaced correctly, everything else is kept.
# A failure means wrong replacements or damaged surrounding text.
def test_mixed_text(scrubber):
    text = "SSN 078-05-1120, acct 000012345, account 87654321 (call 555-123-4567)."
    out, records = scrubber.scrub(text, "p1")
    assert out == "SSN XXX-XX-XXXX, acct ACCT1, account ACCT4 (call 555-123-4567)."
    assert [(r.kind, r.original, r.replacement, r.new_id) for r in records] == [
        ("ssn", "078-05-1120", "XXX-XX-XXXX", False),
        ("account", "000012345", "ACCT1", False),
        ("account", "87654321", "ACCT4", True),
    ]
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
# A failure means an SSN gets a dictionary ID (and is stored in the file).
def test_bare_ssn_beats_new_account(scrubber):
    out, records = scrubber.scrub("Account holder SSN 123456789", "x")
    assert out == "Account holder SSN XXX-XX-XXXX"
    assert scrubber.dictionary.new_rows == []


# Scenario: column headers.
# Protects: header hints mark plain cell values; exclude words cancel.
# A failure means spreadsheet columns are missed or wrongly scrubbed.
def test_column_headers(scrubber):
    assert scrubber.scrub("87654321", "x", column_header="Account Number")[0] == "ACCT4"
    assert scrubber.scrub("123456789", "x", column_header="SSN")[0] == "XXX-XX-XXXX"
    assert scrubber.scrub("5551234567", "x", column_header="Account Phone")[0] == "5551234567"
    assert scrubber.scrub("76543210", "x", column_header="Order")[0] == "76543210"


# Scenario: last3 mode.
# Protects: accounts keep only the last 3 digits; the dictionary is never
# consulted or changed.
# A failure means last3 mode leaks digits or edits the dictionary.
def test_last3_mode(make_settings, dictionary_path):
    d = AccountDictionary.load(dictionary_path)
    s = TextScrubber(make_settings(mode="last3"), d)
    out, records = s.scrub("acct 0000-12345 and account 87654321", "x")
    assert out == "acct ****-**345 and account *****321"
    assert d.new_rows == [] and s.dictionary is None


# Scenario: dictionary mode without a dictionary.
# Protects: a programming mistake fails loudly instead of skipping accounts.
# A failure means accounts could pass through unscrubbed.
def test_dictionary_mode_requires_dictionary(make_settings):
    with pytest.raises(ValueError):
        TextScrubber(make_settings(), None)


# Scenario: whole texts that are, or are not, something this tool writes, in
# dictionary mode and in last3 mode.
# Protects: is_own_replacement knows an ID, the SSN text and (last3 only) a
# masked account, and takes nothing else for one, not even text that merely
# contains one.
# A failure means a second scrub of a PDF reads its text in the wrong order.
def test_is_own_replacement(make_settings, dictionary_path, scrubber):
    last3 = TextScrubber(make_settings(mode="last3"))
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
    """Plan a page text with headed cells; return ([(kind, original)], review).

    headers  {cell text: heading above it}; each cell text is in text once
    """
    cells = [ColumnCell(text.index(value), text.index(value) + len(value), header)
             for value, header in headers.items()]
    scrubber.start_review()
    records = [record for *_, record in scrubber.plan(text, "page 1", columns=cells)]
    return ([(r.kind, r.original) for r in records],
            [item.original for item in scrubber.take_review()[0]])


# Scenario: one page text holding a labelled account, a known account, a new
# account and a plain SSN; headings are known for the last two cells only.
# Protects: headed cells are added to what the page text already gave.
# A failure means a table on a page hides the labelled numbers around it.
def test_columns_add_to_page_findings(scrubber):
    text = "acct 87654321\nPaid 000012345\nNotes 66001122 Closed 212345678"
    found, review = plan_cells(scrubber, text, {"66001122": "Account Number", "212345678": "SSN"})
    assert found == [("account", "87654321"), ("account", "000012345"),
                     ("account", "66001122"), ("ssn", "212345678")]
    assert review == []


# Scenario: the page text and the heading above a cell disagree on its kind:
# "Account" is the nearest word, "SSN" is the heading.
# Protects: the heading wins for a new number; a known account stays one.
# A failure means an SSN is written into the dictionary as an account.
def test_column_decides_kind(scrubber):
    assert plan_cells(scrubber, "Account 212345678", {"212345678": "SSN"})[0] == [("ssn", "212345678")]
    assert scrubber.dictionary.new_rows == []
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
    assert plan_cells(scrubber, text, {"5678 9012": "Account Number"})[0] == [
        ("account", "1234 5678 9012 3456")]


# Scenario: two numbers after "Account", in one cell and in two.
# Protects: a space between two cells of a row doesn't make a list, for
# digits-only numbers and ones with letters; within a cell it still does.
# A failure means the order number next to an account is replaced.
@pytest.mark.parametrize("first, second", [("66001122", "77001133"), ("AB7654321", "CD7654321")])
def test_cell_starts_end_a_list(make_settings, dictionary_path, first, second):
    text = f"Account {first} {second}"
    # No cells; a cell starting at the second number; one at the first only.
    for cell_starts, expected in (((), [first, second]),
                                  ((text.index(second),), [first]),
                                  ((text.index(first),), [first, second])):
        # A fresh dictionary each time, so neither number is known already.
        s = TextScrubber(make_settings(with_letters="keyword"),
                         AccountDictionary.load(dictionary_path))
        planned = s.plan(text, "page 1", cell_starts=cell_starts)
        assert [record.original for *_, record in planned] == expected


# Scenario: a spreadsheet cell or paragraph holding a known account, a space
# and another number, in both orders of labelling.
# Protects: without a label the second number is listed for review, not
# replaced, in every file type; after a label it is still part of the list.
# A failure means a number beside a known account silently gets an ID, or a
# labelled list is only half replaced.
def test_number_beside_known_account_is_listed(scrubber):
    assert scrubber.scrub("Paid 000012345 77001133", "B2")[0] == "Paid ACCT1 77001133"
    assert [item.original for item in scrubber.take_review()[0]] == ["77001133"]
    assert scrubber.scrub("Accounts 000012345 77001133", "B3")[0] == "Accounts ACCT1 ACCT4"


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
