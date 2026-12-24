"""
WHAT IS UNDER TEST
    scrubber/tables.py: header_rows(), which finds the header row that
    applies to each row of a table.

HOW IT WORKS
    Tables are written as text, one line per row and "|" between cells, and
    the returned list of row indexes (0 = first row, None = no header) is
    compared in full. No document files; every number is made up.
"""

from __future__ import annotations

import pytest

from scrubber.dictionary import AccountDictionary
from scrubber.scrub import TextScrubber
from scrubber.tables import header_rows
from tests.conftest import approve, write_dictionary

N = None  # keeps the expected lists short


@pytest.fixture
def scrubber(make_settings, dictionary_path):
    return TextScrubber(make_settings(), AccountDictionary.load(dictionary_path))


def grid(text: str):
    """Turn "a|b" lines into rows of cells; an empty line is an empty row."""
    return [line.split("|") for line in text.strip("\n").split("\n")]


# Scenario: account tables whose header sits below title or detail lines,
# with and without an empty row, with a first account that isn't filled in,
# and with a label holding a digit.
# Protects: the real header is found and applies to every row below it.
# A failure means new account numbers under a title are missed.
@pytest.mark.parametrize("text, expected", [
    ("Bank export\nMade 2026-01-15\n\nClient|Account Number|Amount\nT0|000012345|10.50\nT1|CD1122334|10.50",
     [N, N, N, N, 3, 3]),
    ("Bank export\nClient|Account Number|Amount\nT0|9988001122|10.50", [N, N, 1]),
    ("Account holder|Ada\nBranch|Main\n\nClient|Account Number\nT0|9988001122", [N, 0, 0, N, 3]),
    ("Bank export\nClient|Account Number|Amount\nT0|N/A|10.50\nT1|9988001122|10.50", [N, N, 1, 1]),
    ("Bank export\nClient|Address 1|Account Number\nT0|12 Main St|9988001122", [N, N, 1]),
    ("Account Number|87654321\nClient|Account Number|Amount\nT0|CD1122334|10.50", [N, N, 1]),
    ("Bank export\n\nClient|SSN\nT0|219099999", [N, N, N, 2]),
])
def test_header_below_titles(scrubber, text, expected):
    assert header_rows(grid(text), scrubber) == expected


# Scenario: a title mentioning an account alone in row 1, above a table of
# orders or a table with no labels at all.
# Protects: a title is not taken for the header of the column below it.
# A failure means order numbers are replaced and added to the dictionary.
@pytest.mark.parametrize("text", [
    "Account Activity Report\nOrder No|Date|Amount\n33000001|2026-01-15|10.50",
    "Account Statement 2026\nOrder No|Date|Amount\n33000001|2026-01-15|10.50",
    "Accounts\nOrder No|Date|Amount\n33000001|2026-01-15|10.50",
    "Account Activity Report\n33000001|2026-01-15|10.50",
    "Checking Account\n33000001|2026-01-15|10.50",
])
def test_title_in_row_one(scrubber, text):
    rows = grid(text)
    assert header_rows(rows, scrubber) == [N] * len(rows)


# Scenario: tables whose first row is the header, or was treated as one
# before titles were recognised, including rows saying "Account closed".
# Protects: row 1 keeps applying to every row below it, as it always has.
# A failure means account numbers found until now are missed.
@pytest.mark.parametrize("text", [
    "Client|Account Number|Amount\nT0|9988001122|10.50\nT1|CD1122334|10.50",
    "Account Activity Report\n9988001122\n9988001123",
    "Account Number\n9988001122|10.50|x\n9988001123|10.50|x",
    "Account Statement||2026-01-15\nOrder No|Date|Amount\n33000001|2026-01-15|10.50",
    "Client|Account Number|Note\nT9|Account closed|n/a\nT0|9988001122|ok",
    # A second line of labels naming a number, with no empty row before it.
    "Account Number|Account Number|Note\nFrom|To Acct No|Text\n9988001122|9988001123|ok",
    "Client|Account Number|Note\nT0|9988001122|ok\n\nT9|Account closed|n/a\nT1|9988001123|ok",
])
def test_row_one_still_counts(scrubber, text):
    rows = grid(text)
    assert header_rows(rows, scrubber) == [N] + [0] * (len(rows) - 1)


# Scenario: two tables in one sheet, with and without an empty row between
# them, and one table whose header is repeated.
# Protects: a new header takes over only after an empty row; a table without
# an account column ends a header found below row 1.
# A failure means the second table is read under the wrong header.
@pytest.mark.parametrize("text, expected", [
    # A second account table after an empty row takes over.
    ("Client|Account Number\nT0|9988001122\n\nAccount No|Date\n9988001123|2026-01-15", [N, 0, 0, N, 3]),
    # An orders table ends a header that was found below a title ...
    ("Bank export\nAccount Number|Amount\n9988001122|10.50\n\nOrder No|Date\n33000001|2026-01-15",
     [N, N, 1, 1, N, N]),
    # Once ended, it stays ended past more labels ...
    ("Bank export\nAccount Number|Amount\n9988001122|10.50\n\nOrder No|Date\n\nItem No|Date\n33000001|x",
     [N, N, 1, 1, N, N, N, N]),
    # ... but not one in row 1, which always applied to the whole sheet.
    ("Account Number|Amount\n9988001122|10.50\n\nOrder No|Date\n33000001|2026-01-15", [N, 0, 0, 0, 0]),
    # With no empty row the first header stays in force.
    ("Bank export\nAccount Number|Amount\n9988001122|10.50\nOrder No|Date\n33000001|2026-01-15",
     [N, N, 1, 1, 1]),
    # A title line of its own between the tables changes nothing.
    ("Client|Account Number\nT0|9988001122\n\nSavings\nAccount No|Date\n9988001123|2026-01-15",
     [N, 0, 0, 0, N, 4]),
    # The same header repeated, without and with an empty row.
    ("Client|Account Number\nT0|9988001122\nClient|Account Number\nT1|9988001123", [N, 0, 0, 0]),
    ("Client|Account Number\nT0|9988001122\n\nClient|Account Number\nT1|9988001123", [N, 0, 0, N, 3]),
    # Gaps inside one table leave its header in force.
    ("Bank export\nClient|Account Number\nT0|9988001122\n\nT1|9988001123", [N, N, 1, 1, 1]),
])
def test_stacked_tables(scrubber, text, expected):
    assert header_rows(grid(text), scrubber) == expected


# Scenario: tables with no usable header: none at all, labels over two lines,
# a heading holding a full date, a sentence beside a label, a first data row without any number, and a
# marked column with no number in the rows that are searched.
# Protects: nothing is guessed; such columns stay "review only".
# A failure means look-alike numbers are replaced without a label.
@pytest.mark.parametrize("text, expected", [
    ("T0|33000001|10.50\nT1|33000002|10.50", [N, 0]),
    ("Bank export\nClient|Account|Amount\nName|Number|Due\nT0|9988001122|10.50", [N, N, N, N]),
    ("Bank export\nAccount Number|Balance 01/31/2026\n9988001122|10.50", [N, N, N]),
    ("Bank export\n" + "Please read this " * 4 + "|Account Number\nT0|9988001122", [N, N, N]),
    ("Bank export\nClient|Account Number\nT0|pending\nT1|9988001122", [N, N, N, N]),
    ("Bank export\nClient|Account Number" + "\nT0|-" * 21 + "\nT1|9988001122", [N] * 24),
])
def test_no_header_found(scrubber, text, expected):
    assert header_rows(grid(text), scrubber) == expected


# Scenario: titled and stacked tables are scrubbed cell by cell, in both
# account modes, with settings and a dictionary allowing 4-digit accounts.
# Protects: the scrubbed copy has the same header rows as the original.
# A failure means scrubbing a file twice changes it again.
@pytest.mark.parametrize("mode", ["dictionary", "last3"])
@pytest.mark.parametrize("text", [
    "Export for account 87654321\nClient|Account Number|SSN\nT0|9988001122|219099999\n\nT1|CD1122334|219-09-9999",
    "Bank export\nAccount Number|Amount\n9988001122|10.50\n\nOrder No|Date\n33000001|2026-01-15",
    "Bank export\nClient|Account Number\nT0|9988001122\n\nAccount 4321|n/a\nT1|9988001123",
    "Account Number|Client\n\nAcct No|Date\nBalance 2026|Date\n9988001122|Ann",
])
def test_same_answer_after_scrubbing(make_settings, dictionary_path, mode, text):
    settings = make_settings(mode=mode, min_digits=4)
    scrubber = TextScrubber(settings, AccountDictionary.load(dictionary_path))
    rows = grid(text)
    before = header_rows(rows, scrubber)

    def scrubbed():
        """Scrub every cell under its own column's header, as the handlers do."""
        after = []
        for row, header in zip(rows, before):
            labels = rows[header] if header is not None else [""] * len(row)
            after.append([scrubber.scrub(cell, "x", column_header=label)[0]
                          for cell, label in zip(row, labels)])
        return after

    assert header_rows(scrubbed(), scrubber) == before  # accounts still readable
    approve(scrubber)
    assert header_rows(rows, scrubber) == before  # known now, not yet replaced
    after = scrubbed()
    assert after != rows  # something was replaced, so the check means something
    assert header_rows(after, scrubber) == before


# Scenario: the header row is worked out for a table with new accounts.
# Protects: looking for headers never adds a dictionary ID.
# A failure means IDs are handed out for numbers nobody replaced.
def test_no_ids_made(make_settings, dictionary_path):
    dictionary = AccountDictionary.load(dictionary_path)
    scrubber = TextScrubber(make_settings(min_digits=4), dictionary)
    header_rows(grid("Bank export\nAccount 4321|Account Number\nT0|9988001122"), scrubber)
    assert dictionary.id_for("9988001122") == ("ACCT4", True)


# Scenario: no rows at all, and rows with nothing in them.
# Protects: empty tables don't crash.
# A failure means one empty sheet fails the whole file.
def test_empty_grid(scrubber):
    assert header_rows([], scrubber) == []
    assert header_rows([[], ["", " "]], scrubber) == [N, 0]


# Scenario: a titled account table with an empty row inside it, followed by a
# row holding only words or a formula, then more accounts.
# Protects: the header stays in force when that row holds a formula or a word
# for a missing value, or "Account closed" in the account column.
# A failure means the accounts below are missed, and ones with letters are not
# even listed for review.
@pytest.mark.parametrize("row", [
    "Total||=SUM(C3:C3)", "Savings|n/a|pending", "Savings|Unknown|open", "Savings||none",
    # "Checking Account" stands above amounts here, but the row is still data.
    "Savings|n/a|Checking Account",
    "Eve|Account closed|ok", "Eve|N/A - account closed|ok", "Eve|=B3|ok",
    # Two such rows, one after the other.
    "Savings|n/a|pending\nEve|Account closed|ok",
])
def test_words_after_a_gap_keep_the_header(scrubber, row):
    text = "Bank export\nClient|Account Number|Amount\nT0|9988001122|10.50\n\n" + row
    text += "\nT1|CD1122334|10.50"
    rows = grid(text)
    assert header_rows(rows, scrubber) == [N, N] + [1] * (len(rows) - 2)


# Scenario: the same table, but the row after the empty row holds only labels:
# other tables (one leaves the account column blank), and an ordinary word that
# can't be told apart from a label.
# Protects: a table of orders is not read under the old header; an account
# table with a weaker label ("Account ID") uses its own.
# A failure means order numbers or IDs are replaced as account numbers.
@pytest.mark.parametrize("row, expected", [
    ("Order No|Date|Amount", N),
    ("Date|Order No", N),
    ("Date|Pending|Available", N),
    ("Order|Closed|Amount", N),
    ("Order No||Amount", N),
    ("Order No|Date|Account Closed", N),
    ("Eve|moved|ok", N),
    ("Client|Account ID|Date", 4),
    ("Client||SSN", 4),
    ("Client|Account Closed|SSN", 4),
])
def test_labels_after_a_gap_end_the_header(scrubber, row, expected):
    text = "Bank export\nClient|Account Number|Amount\nT0|9988001122|10.50\n\n" + row
    text += "\nT1|33000001|219099999"
    assert header_rows(grid(text), scrubber) == [N, N, 1, 1, N, expected]


# Scenario: an empty row inside a titled table, a row of data in words, then
# the labels of a table of orders, or of a second account table.
# Protects: the row of data doesn't use up the empty row, so the labels below
# it are still recognised.
# A failure means order numbers are replaced under the old header.
@pytest.mark.parametrize("labels, expected", [
    ("Order No|Order Ref|Amount", N),
    ("Client|Date|Account Number", 5),
])
def test_labels_after_a_row_of_data(scrubber, labels, expected):
    text = "Bank export\nClient|Account Number|Amount\nT0|9988001122|10.50\n\nSavings|n/a|pending\n"
    text += labels + "\nT1|33000001|33000002"
    assert header_rows(grid(text), scrubber) == [N, N, 1, 1, 1, N, expected]


# Scenario: a table without a header whose first row says "Account closed".
# Protects: a word for a missing value is never taken for a header.
# A failure means unlabelled numbers are replaced under a data row.
def test_account_closed_is_not_a_header(scrubber):
    text = "Bank export\nEve|Account closed|none\nT0|33000001|10.50"
    assert header_rows(grid(text), scrubber) == [N, N, N]


# Scenario: a dictionary holding a short entry with letters (AB12), a label
# containing it, and account keywords in either order, one of which can never
# mark a column by itself ("account phone" holds an exclude word).
# Protects: the header rows don't depend on the order keywords are written in,
# and are the same before and after a scrub.
# A failure means reordering a setting, or scrubbing twice, changes a file.
@pytest.mark.parametrize("keywords", [("account phone", "account"), ("account", "account phone")])
def test_keyword_order_makes_no_difference(make_settings, tmp_path, keywords):
    entries = write_dictionary(tmp_path / "short.xlsx", [("AB12", "ACC8")])
    scrubber = TextScrubber(make_settings(account_keywords=keywords, dictionary=entries),
                            AccountDictionary.load(entries))
    rows = grid("Account Number|Client\n\nAcct No|Account Number\nBranch AB12|Ann\n9988001122|87654321")
    before = header_rows(rows, scrubber)
    after = [list(row) for row in rows]
    after[3][0] = scrubber.scrub(rows[3][0], "x", column_header="Account Number")[0]
    assert after != rows  # the short entry was replaced
    assert before == header_rows(after, scrubber)
