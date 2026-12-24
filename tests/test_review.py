"""
WHAT IS UNDER TEST
    The "numbers to review" list: long numbers left unchanged, listed so a
    person can check whether any is an unlabelled account number.
    detectors.find_review_numbers, TextScrubber's review collection, the
    printed and CSV report, every file handler, and the command line.

HOW IT WORKS
    Detector tests are pure string checks. Scrubber tests call scrub() and
    then take_review(). Handler tests build small made-up documents. CLI
    tests run the real command on a temporary folder. Every number is made up.
"""

from __future__ import annotations

import csv
from pathlib import Path

import docx
import openpyxl
import pymupdf
import pytest

from scrubber import cli
from scrubber import run as run_module
from scrubber.detectors import find_formatted_ssns, find_review_numbers
from scrubber.dictionary import AccountDictionary
from scrubber.handlers import FileResult
from scrubber.handlers.excel_handler import scrub_xlsx
from scrubber.handlers.pdf_handler import scrub_pdf
from scrubber.handlers.word_handler import scrub_docx
from scrubber.report import FileReport, format_report, write_report_csv
from scrubber.scrub import MAX_REVIEW_PER_FILE, ReviewItem, TextScrubber
from tests.conftest import SAMPLE_ROWS, read_dictionary, write_dictionary

EXCLUDE = ("phone", "tel", "fax", "zip", "date", "amount", "invoice")


def review(text, min_digits=6):
    """The review numbers find_review_numbers lists in text (SSNs taken)."""
    found = find_review_numbers(text, taken=find_formatted_ssns(text),
                                exclude=EXCLUDE, min_digits=min_digits)
    return [f.text for f in found]


@pytest.fixture
def scrubber(make_settings, dictionary_path):
    """A dictionary-mode TextScrubber with the sample dictionary."""
    return TextScrubber(make_settings(), AccountDictionary.load(dictionary_path))


# ---------------------------------------------------------------------------
# Detector
# ---------------------------------------------------------------------------

# Scenario: unlabelled long numbers in ordinary sentences.
# Protects: they are listed, whatever their layout (plain, dashed, grouped).
# A failure means unlabelled account numbers are never brought to anyone's
# attention.
@pytest.mark.parametrize("text, expected", [
    ("Payment from 98765432 received", ["98765432"]),
    ("Ref 4455-667788 and 1234 5678 9012 3456", ["4455-667788", "1234 5678 9012 3456"]),
    ("Member 123456", ["123456"]),
])
def test_unlabelled_numbers_listed(text, expected):
    assert review(text) == expected


# Scenario: numbers that are clearly not accounts.
# Protects: phones, ISO dates, numbers after exclude words, money, decimals,
# slash dates, short numbers and codes glued to letters are left off.
# A failure means the list fills with noise nobody will read.
@pytest.mark.parametrize("text", [
    "Call 555-123-4567 or (555) 123-4567 or +1 555 123 4567 or 555.123.4567",
    "Shipped 2024-01-15",
    "Phone: 5551234567",
    "Invoice 20240115 and zip 902101234",
    "Total $1,234,567 or 1234567.89 on 01/15/2024",
    "Order 12345",
    "Code ABC1234567 and ID-12345678",
])
def test_not_account_numbers_left_off(text):
    assert review(text) == []


# Scenario: an SSN already being replaced.
# Protects: numbers that are replaced are never listed as well.
# A failure means the list repeats what was already scrubbed.
def test_taken_numbers_not_listed():
    assert review("SSN 123-45-6789") == []


# Scenario: the minimum length setting.
# Protects: the list uses the same minimum as new account numbers.
# A failure means the list ignores the user's min_digits setting.
def test_min_digits_respected():
    assert review("Ref 1234567", min_digits=8) == []
    assert review("Ref 12345678", min_digits=8) == ["12345678"]


# Scenario: a 9-digit number that could be a real SSN (no label), and
# 9-digit numbers that cannot; a possible SSN even when min_digits is above 9.
# Protects: possible SSNs get reason "nine_digits" so they are grouped
# separately from other unlabelled numbers, and are listed even when
# min_digits would otherwise suppress them.
# A failure means a bare SSN stays readable and nobody is told.
def test_nine_digits_marked_possible_ssn():
    from scrubber.detectors import find_review_numbers, find_formatted_ssns

    def reasons(text, min_digits=6):
        found = find_review_numbers(text, taken=find_formatted_ssns(text),
                                    exclude=EXCLUDE, min_digits=min_digits)
        return [(f.text, f.reason) for f in found]

    # 234567890: area 234, group 56, serial 7890 — valid SSN shape.
    assert ("234567890", "nine_digits") in reasons("ref 234567890")
    # 000123456: area 000 — not a valid SSN; treated as ordinary unlabelled.
    assert ("000123456", "unlabelled") in reasons("ref 000123456")
    # 912345678: area 9xx — not a valid SSN.
    assert ("912345678", "unlabelled") in reasons("ref 912345678")
    # With min_digits=10, the 9-digit possible SSN is still listed (never cut).
    assert ("234567890", "nine_digits") in reasons("ref 234567890", min_digits=10)
    # An 8-digit non-SSN number is not listed when min_digits=10.
    assert reasons("ref 23456789", min_digits=10) == []


# ---------------------------------------------------------------------------
# Scrubber collection
# ---------------------------------------------------------------------------

# Scenario: a cell with a labelled and an unlabelled number.
# Protects: the labelled one is replaced, only the other is listed, with
# its location; take_review starts a fresh list.
# A failure means the list mixes replaced numbers or leaks between files.
def test_scrubber_collects_unreplaced(scrubber):
    text, records = scrubber.scrub("Account 87654321, ref 99887766", "row 2")
    assert len(records) == 1 and "87654321" not in text
    items, more = scrubber.take_review()
    assert items == [ReviewItem("99887766", "row 2")] and more == 0
    assert scrubber.take_review() == ([], 0)


# Scenario: the same text scrubbed twice at the same location (Word reads
# tracked-change paragraphs in two views).
# Protects: each number is listed once per location.
# A failure means duplicate lines in the review list.
def test_duplicates_listed_once(scrubber):
    scrubber.scrub("ref 99887766", "body, paragraph 1")
    scrubber.scrub("ref 99887766", "body, paragraph 1")
    scrubber.scrub("ref 99887766", "body, paragraph 2")
    items, _ = scrubber.take_review()
    assert [i.location for i in items] == ["body, paragraph 1", "body, paragraph 2"]


# Scenario: one number written with and without leading zeros at the same
# location ("ref 99887766 (0099887766)").
# Protects: it is listed once, as it is one account number; other
# locations still list it.
# A failure means the review list shows one account as two numbers.
def test_leading_zero_forms_listed_once(scrubber):
    scrubber.scrub("ref 99887766 (0099887766)", "row 2")
    scrubber.scrub("ref 0099887766", "row 3")
    items, _ = scrubber.take_review()
    assert items == [ReviewItem("99887766", "row 2"), ReviewItem("0099887766", "row 3")]


# Scenario: a column headed with an exclude word ("Phone", "Amount").
# Protects: numbers in such columns are not listed.
# A failure means whole phone or amount columns flood the list.
def test_excluded_column_not_listed(scrubber):
    scrubber.scrub("98765432", "row 2, column B (Amount)", column_header="Amount")
    assert scrubber.take_review() == ([], 0)


# Scenario: more numbers in one file than the list holds.
# Protects: the list is capped and the rest are counted.
# A failure means a number-heavy file produces an unreadable report.
def test_review_list_capped(scrubber):
    for n in range(MAX_REVIEW_PER_FILE + 5):
        scrubber.scrub(f"ref {10000000 + n}", f"row {n}")
    items, more = scrubber.take_review()
    assert len(items) == MAX_REVIEW_PER_FILE and more == 5


# Scenario: review_numbers = no in settings.
# Protects: the setting turns the list off.
# A failure means the user can't turn off a list they don't want.
def test_setting_turns_list_off(make_settings, dictionary_path):
    scrubber = TextScrubber(make_settings(review_numbers=False), AccountDictionary.load(dictionary_path))
    scrubber.scrub("ref 99887766", "row 2")
    assert scrubber.take_review() == ([], 0)


# Scenario: review_numbers in settings.ini, valid and invalid.
# Protects: the new setting is read and checked like the others.
# A failure means a typo in settings.ini is silently ignored.
def test_setting_read_from_file(tmp_path):
    from scrubber.settings import SettingsError, load_settings

    ini = tmp_path / "s.ini"
    ini.write_text("[report]\nreview_numbers = no\n")
    assert load_settings(ini).review_numbers is False
    ini.write_text("")
    assert load_settings(ini).review_numbers is True
    ini.write_text("[report]\nreview_numbers = maybe\n")
    with pytest.raises(SettingsError, match="review_numbers"):
        load_settings(ini)


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------

REVIEW_REPORT = [FileReport("a.csv", FileResult(),
                            review=[ReviewItem("99887766", "row 2, column B (Ref)")], review_more=3)]


# Scenario: a file with numbers to review, masked and shown in full.
# Protects: the heading, masking (last 3 digits), the "more" line and the
# summary total.
# A failure means the list leaks full numbers by default or is unreadable.
def test_printed_report():
    text = format_report(REVIEW_REPORT, header="h", output_folder="out", show_originals=False)
    assert "Long numbers left unchanged" in text
    assert "row 2, column B (Ref)  *****766" in text and "99887766" not in text
    assert "...and 3 more" in text and "4 long numbers to review" in text
    shown = format_report(REVIEW_REPORT, header="h", output_folder="out", show_originals=True)
    assert "99887766" in shown


# Scenario: the --report CSV with numbers to review.
# Protects: one "review" row per number (masked) plus the "more" row.
# A failure means the CSV misses the list or leaks full numbers.
def test_csv_report(tmp_path):
    path = tmp_path / "r.csv"
    write_report_csv(path, REVIEW_REPORT, show_originals=False)
    rows = list(csv.reader(path.open()))
    review_rows = [r for r in rows if r[2] == "review"]
    assert review_rows[0][:4] == ["a.csv", "row 2, column B (Ref)", "review", "*****766"]
    assert "3 more" in review_rows[1][5]
    assert "99887766" not in path.read_text()


# ---------------------------------------------------------------------------
# Each file type
# ---------------------------------------------------------------------------

# Scenario: an Excel sheet with an unlabelled number and a phone column.
# Protects: Excel cells feed the list, with their location, and excluded
# columns stay out.
# A failure means unlabelled numbers in spreadsheets are never listed.
def test_excel(tmp_path, scrubber):
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.append(["Ref", "Phone"])
    sheet.append([99887766, 5551234567])
    workbook.save(tmp_path / "in.xlsx")
    scrub_xlsx(tmp_path / "in.xlsx", tmp_path / "out.xlsx", scrubber)
    items, _ = scrubber.take_review()
    assert [i.original for i in items] == ["99887766"]
    assert "A2" in items[0].location


# Scenario: a Word paragraph with an unlabelled number.
# Protects: Word text feeds the list.
# A failure means unlabelled numbers in Word files are never listed.
def test_word(tmp_path, scrubber):
    document = docx.Document()
    document.add_paragraph("Reference 99887766 on file.")
    document.save(tmp_path / "in.docx")
    scrub_docx(tmp_path / "in.docx", tmp_path / "out.docx", scrubber)
    items, _ = scrubber.take_review()
    assert [i.original for i in items] == ["99887766"]


# Scenario: a PDF page with an unlabelled number.
# Protects: PDF page text feeds the list, located by page.
# A failure means unlabelled numbers in PDFs are never listed.
def test_pdf(tmp_path, scrubber):
    document = pymupdf.open()
    document.new_page().insert_text((72, 72), "Reference 99887766 on file.")
    document.save(tmp_path / "in.pdf")
    scrub_pdf(tmp_path / "in.pdf", tmp_path / "out.pdf", scrubber)
    items, _ = scrubber.take_review()
    assert [i.original for i in items] == ["99887766"]
    assert items[0].location.startswith("page 1")


# ---------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------

def _run_cli(tmp_path, files, *extra):
    """Write files into tmp_path/in and run the real command; return its exit code."""
    inputs = tmp_path / "in"
    inputs.mkdir()
    for name, text in files.items():
        (inputs / name).write_text(text)
    dictionary = write_dictionary(tmp_path / "accounts.xlsx", SAMPLE_ROWS)
    settings = tmp_path / "s.ini"
    settings.write_text(f"[paths]\ndictionary = {dictionary}\noutput_folder = {tmp_path / 'out'}\n")
    return cli.main([str(inputs), "--settings", str(settings), *extra])


# Scenario: a number labelled in one file and unlabelled in another, plus an
# unlabelled number in a file name.
# Protects: the discovery pass makes the labelled number known everywhere,
# so only truly unknown numbers are listed, including ones in names.
# A failure means the list shows numbers that were in fact replaced.
def test_cli_lists_only_unknown_numbers(tmp_path, capsys):
    code = _run_cli(tmp_path, {
        "a.csv": "note\nsee 87654321\n",          # unlabelled here...
        "b.csv": "note\nAccount 87654321\n",      # ...labelled here
        "Ref 55443322.csv": "note\nref 99887766\n",
    }, "--report", str(tmp_path / "r.csv"))
    assert code == 0
    listed = [(r[0], r[1], r[3]) for r in csv.reader((tmp_path / "r.csv").open()) if r[2] == "review"]
    assert listed == [("Ref 55443322.csv", "file name", "*****322"),
                      ("Ref 55443322.csv", "row 2, column A (note)", "*****766")]
    out = capsys.readouterr().out
    assert "87654321" not in out and "99887766" not in out
    assert ("87654321", "ACCT4") in read_dictionary(tmp_path / "accounts.xlsx")


# Scenario: the CSV report from the command line.
# Protects: --report includes the review rows.
# A failure means the saved report misses the list.
def test_cli_csv_report(tmp_path):
    assert _run_cli(tmp_path, {"a.csv": "note\nref 99887766\n"},
                    "--report", str(tmp_path / "r.csv")) == 0
    rows = list(csv.reader((tmp_path / "r.csv").open()))
    assert any(r[2] == "review" and r[3] == "*****766" for r in rows)


# Scenario: a file that fails, then one that succeeds.
# Protects: a failed file's partial review list never leaks into the next
# file's list.
# A failure means numbers are listed under the wrong file.
def test_failed_file_does_not_leak_review(tmp_path, scrubber):
    job_bad = run_module.Job(tmp_path / "bad.docx", Path("bad.docx"))
    (tmp_path / "bad.docx").write_text("ref 99887766 not a zip")
    report = run_module._scrub_one(job_bad, tmp_path / "stage", scrubber)
    assert report.error and report.review == []
    (tmp_path / "ok.csv").write_text("note\nhello\n")
    report = run_module._scrub_one(run_module.Job(tmp_path / "ok.csv", Path("ok.csv")), tmp_path / "stage", scrubber)
    assert report.review == []
