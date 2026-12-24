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
from scrubber.scrub import TextScrubber, mask_account, mask_ssn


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
