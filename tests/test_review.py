"""
WHAT IS UNDER TEST
    The list of suspected numbers: account-like numbers that are left
    unchanged and shown to a person, with the reason each is suspected.
    detectors.find_review_numbers and find_beside_lettered, what TextScrubber
    collects, the printed and CSV report, every file handler, and whole runs.

HOW IT WORKS
    Detector tests are pure string checks. Scrubber tests call scrub() and
    then take_suspects(). Report tests build FileReports by hand and merge
    them as a run does. Handler tests build small made-up documents. Whole
    runs use run_scrub() or the real command on a temporary folder. Every
    number is made up.
"""

from __future__ import annotations

import csv
from pathlib import Path

import docx
import openpyxl
import pymupdf
import pytest

from scrubber import cli
from scrubber import detectors
from scrubber import run as run_module
from scrubber.detectors import Finding, find_formatted_ssns, find_review_numbers, normalize_separators
from scrubber.dictionary import AccountDictionary
from scrubber.handlers import FileResult
from scrubber.handlers.excel_handler import scrub_xlsx
from scrubber.handlers.pdf_handler import scrub_pdf
from scrubber.handlers.word_handler import scrub_docx
from scrubber.report import (
    MAX_UNSURE_ROWS,
    SCREEN_ROWS,
    FileReport,
    format_report,
    readable_note,
    write_report_csv,
)
from scrubber.scrub import TextScrubber
from scrubber.settings import load_settings
from scrubber.suspects import MAX_PLACES, REASON_TEXT, Sighting, collect_suspects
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
# Protects: neither is replaced and both are listed, with their location and
# their own reason; take_suspects starts a fresh list.
# A failure means a number stays readable unlisted, or lists leak between files.
def test_scrubber_collects_unreplaced(scrubber):
    text = "Account 87654321, ref 99887766"
    assert scrubber.scrub(text, "row 2") == (text, [])
    assert scrubber.take_suspects() == [Sighting("87654321", "row 2", "label"),
                                        Sighting("99887766", "row 2", "unlabelled")]
    assert scrubber.take_suspects() == []


# Scenario: the same text scrubbed twice at the same location (Word reads
# tracked-change paragraphs in two views).
# Protects: each number is listed once per location.
# A failure means duplicate entries in the list.
def test_duplicates_listed_once(scrubber):
    scrubber.scrub("ref 99887766", "body, paragraph 1")
    scrubber.scrub("ref 99887766", "body, paragraph 1")
    scrubber.scrub("ref 99887766", "body, paragraph 2")
    assert [s.location for s in scrubber.take_suspects()] == ["body, paragraph 1", "body, paragraph 2"]


# Scenario: one number written with and without leading zeros at the same
# location ("ref 99887766 (0099887766)").
# Protects: it is listed once, as it is one account number, in its longest
# form; other locations still list it.
# A failure means the list shows one account as two numbers, or loses the
# leading zeros the owner needs for the dictionary.
def test_leading_zero_forms_listed_once(scrubber):
    scrubber.scrub("ref 99887766 (0099887766)", "row 2")
    scrubber.scrub("ref 99887766", "row 3")
    assert scrubber.take_suspects() == [Sighting("0099887766", "row 2", "unlabelled"),
                                        Sighting("99887766", "row 3", "unlabelled")]


# Scenario: a column headed with an exclude word ("Phone", "Amount").
# Protects: numbers in such columns are not listed, nor is a value with
# letters beside one.
# A failure means whole phone or amount columns flood the list.
def test_excluded_column_not_listed(scrubber):
    scrubber.scrub("98765432, EF7700113", "row 2, column B (Amount)", column_header="Amount")
    assert scrubber.take_suspects() == []


# Scenario: 5,000 suspected numbers in one file.
# Protects: the scrubber keeps every one of them.
# A failure means numbers stay readable in a big file and nobody is told.
def test_nothing_cut_while_collecting(scrubber):
    for n in range(5000):
        scrubber.scrub(f"ref {10000000 + n}", f"row {n}")
    assert len(scrubber.take_suspects()) == 5000


# Scenario: review_numbers = no, with a number of each kind.
# Protects: only long numbers with no label are left out; a likely account and
# a possible SSN are still listed.
# A failure means turning off the noise also hides likely accounts.
def test_setting_hides_only_unlabelled(make_settings, dictionary_path):
    def reasons(**changes):
        """The reasons listed for one text with these settings."""
        s = TextScrubber(make_settings(**changes), AccountDictionary.load(dictionary_path))
        s.scrub("ref 99887766. Also 234567890. Account AB7654321", "row 2")
        return [sighting.reason for sighting in s.take_suspects()]

    assert reasons() == ["unlabelled", "nine_digits", "label"]
    assert reasons(review_numbers=False) == ["nine_digits", "label"]


# Scenario: one PDF page holds a number with letters twice: first beside a
# known account, with no label, then after "Account".
# Protects: everything on a page is in the place "page 1", and the better
# reason wins there, so the number is a likely account.
# A failure means a labelled account is shown as a guess and gives no warning.
def test_better_reason_on_one_page(tmp_path, scrubber):
    document = pymupdf.open()
    page = document.new_page()
    page.insert_text((72, 72), "Paid 000012345 EF7700113 today.")
    page.insert_text((72, 300), "Account EF7700113 was closed.")
    document.save(tmp_path / "in.pdf")
    scrub_pdf(tmp_path / "in.pdf", tmp_path / "out.pdf", scrubber)
    assert scrubber.take_suspects() == [Sighting("EF7700113", "page 1", "label")]


def suspects_of_cell(tmp_path, make_settings, text, **changes):
    """Run run_scrub on a CSV whose one data cell holds text.

    66001122 is in the dictionary. Returns {number: reason} for the run.
    """
    dictionary = write_dictionary(tmp_path / "known.xlsx", [("66001122", "ACCT1")])
    source = tmp_path / "cell.csv"
    with source.open("w", newline="") as handle:
        csv.writer(handle).writerows([["Note", "Other"], [text, "x"]])  # quotes a comma
    result = run_module.run_scrub([source], make_settings(dictionary=dictionary, **changes))
    assert result.exit_code == 0 and result.reports[0].copied
    return {s.number: s.reason for s in result.suspects}


# Scenario: whole runs on a cell where values follow a number that is only
# listed ("Paid 66001122 11112222, EF7700113": only the first is known).
# Protects: a value with letters there is listed too, on through a list and
# past a date; with_letters = off or column lists only the digits. A date, one
# of our IDs, a short code and a value with nothing before it are not listed.
# A failure means an account with letters is neither replaced nor listed.
@pytest.mark.parametrize("text, changes, expected", [
    ("Paid 66001122 11112222, EF7700113", {}, {"11112222": "unlabelled", "EF7700113": "beside"}),
    ("Paid 66001122 11112222, EF7700113", {"with_letters": "keyword"},
     {"11112222": "unlabelled", "EF7700113": "beside"}),
    ("Paid 66001122 11112222, EF7700113", {"with_letters": "off"}, {"11112222": "unlabelled"}),
    ("Paid 66001122 11112222, EF7700113", {"with_letters": "column"}, {"11112222": "unlabelled"}),
    ("Paid 11112222, EF7700113 and GH7700114", {},
     {"11112222": "unlabelled", "EF7700113": "beside", "GH7700114": "beside"}),
    ("Paid 11112222, 15-Jan-2026, EF7700113", {}, {"11112222": "unlabelled", "EF7700113": "beside"}),
    ("paid EF7700113 today", {}, {}),
    ("Paid 11112222 for EF7700113", {}, {"11112222": "unlabelled"}),
    ("Paid 66001122 11112222, 15-Jan-2026", {}, {"11112222": "unlabelled"}),
    ("Paid 66001122 11112222, ACCT4", {}, {"11112222": "unlabelled"}),
    ("Paid 66001122 11112222, Q3FY24", {}, {"11112222": "unlabelled"}),
])
def test_lettered_after_listed_number(tmp_path, make_settings, text, changes, expected):
    assert suspects_of_cell(tmp_path, make_settings, text, **changes) == expected


class CountedInt(int):
    """A position in a text that counts how often it is compared with another."""

    compared = 0


def _counting(name):
    """CountedInt's version of one of int's comparisons."""
    real = getattr(int, name)

    def compare(self, other):
        """Compare as int does, and count it."""
        CountedInt.compared += 1
        return real(self, other)
    return compare


for _name in ("__lt__", "__le__", "__gt__", "__ge__"):
    setattr(CountedInt, _name, _counting(_name))


# Scenario: a page text crowded with known, listed, phone-shaped and lettered
# values, at two sizes.
# Protects: collecting the suspected numbers of a page four times as big takes
# about four times the comparisons and connector checks, not sixteen.
# A failure means a PDF page with thousands of cells keeps the scrubber busy
# for minutes.
def test_collecting_grows_with_the_page(monkeypatch, make_settings, dictionary_path):
    s = TextScrubber(make_settings(), AccountDictionary.load(dictionary_path))
    cells = ["000012345", "{0}", "EF{0}", "555-123-4567", "word", "Account AB{0}", "{0}, GH{0}"]

    def work(count):
        """How much is compared to collect from a page of this many cells."""
        text = normalize_separators(
            "\n".join(cells[n % len(cells)].format(60000000 + n) for n in range(count)))
        found, listed = s._find(text)
        checks = [0]
        connector = detectors.LIST_CONNECTOR

        class Connector:
            """LIST_CONNECTOR, counting how often it is tried."""

            @staticmethod
            def fullmatch(*args):
                checks[0] += 1
                return connector.fullmatch(*args)

        def counted(start, end, *rest, **named):
            """A Finding whose positions count their comparisons."""
            return Finding(CountedInt(start), CountedInt(end), *rest, **named)

        with monkeypatch.context() as patch:
            patch.setattr(detectors, "LIST_CONNECTOR", Connector)
            patch.setattr(detectors, "Finding", counted)
            CountedInt.compared = 0
            s._collect(text, [counted(f.start, f.end, f.kind, f.text) for f in found],
                       [counted(f.start, f.end, f.kind, f.text, reason=f.reason) for f in listed],
                       "page 1", "", True)
        assert len(s.take_suspects()) > count / 3  # the page really is crowded
        return CountedInt.compared + checks[0]

    small, large = work(700), work(2800)
    assert 0 < large < 6 * small


# Scenario: review_numbers in settings.ini, valid and invalid.
# Protects: the new setting is read and checked like the others.
# A failure means a typo in settings.ini is silently ignored.
def test_setting_read_from_file(tmp_path):
    from scrubber.settings import SettingsError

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

def printed(reports, **options):
    """Print reports as a run does: suspects merged from the files with a copy."""
    suspects = collect_suspects((r.name, r.suspects) for r in reports if r.copied)
    options = {"header": "h", "output_folder": "out", "show_originals": False, **options}
    return format_report(reports, suspects=suspects, **options)


def csv_rows(path, reports, show_originals=False):
    """Write the report CSV as a run does; return its rows."""
    suspects = collect_suspects((r.name, r.suspects) for r in reports if r.copied)
    write_report_csv(path, reports, suspects, show_originals)
    return list(csv.reader(path.open(encoding="utf-8")))


# The owner's approved example: three files, two likely accounts, one of them
# in two files, and a possible SSN.
EXAMPLE = [
    FileReport("clients.csv", FileResult(), suspects=[
        Sighting("87654321", "row 3, column B", "column")]),
    FileReport("letter.docx", FileResult(), suspects=[
        Sighting("87654321", "body, paragraph 2", "label"),
        Sighting("44332222", "body, paragraph 5", "label")]),
    FileReport("notes.csv", FileResult(), suspects=[
        Sighting("234567890", "row 8, column A", "nine_digits")]),
]


# Scenario: the example the owner approved, printed.
# Protects: the list comes after the files and before the summary, with a
# total per group and the reason and places of each number; the warning is
# right under the summary; numbers are masked unless originals are shown.
# A failure means the owner doesn't see what was approved, or full numbers
# leak to the screen.
def test_printed_list_matches_approved_example():
    text = printed(EXAMPLE)
    assert text.endswith("""notes.csv
  (nothing replaced)

Suspected account numbers: NOT replaced
  Likely accounts (2)
    *****321  under an account heading   clients.csv: row 3, column B; letter.docx: body, paragraph 2
    *****222  after an account word      letter.docx: body, paragraph 5
  Possible SSNs (1)
    ******890  9 digits with no label   notes.csv: row 8, column A

Summary: 3 scrubbed, 0 skipped | 0 SSNs, 0 account numbers
WARNING: 2 likely account numbers and 1 possible SSN are STILL READABLE in the scrubbed copies.
Output: out""")
    assert "87654321  under" in printed(EXAMPLE, show_originals=True)


# Scenario: every mix of groups, one and several of each.
# Protects: likely accounts and possible SSNs give the warning, with a zero
# part left out and the right plurals; unsure numbers alone give a milder
# line; nothing suspected gives none.
# A failure means the owner is not warned, or is warned about nothing.
def test_readable_note():
    def note(*reasons):
        """The note for one number per reason."""
        return readable_note(collect_suspects(
            [("a.csv", [Sighting(str(10000000 + n), "x", r) for n, r in enumerate(reasons)])]))

    end = "STILL READABLE in the scrubbed copies."
    assert note("column", "list", "nine_digits") == \
        f"WARNING: 2 likely account numbers and 1 possible SSN are {end}"
    assert note("look_alike", "unlabelled") == f"WARNING: 1 likely account number is {end}"
    assert note("nine_digits", "nine_digits") == f"WARNING: 2 possible SSNs are {end}"
    assert note("beside", "unlabelled") == "2 long numbers with no label left unchanged; check the list."
    assert note("unlabelled") == "1 long number with no label left unchanged; check the list."
    assert note() == ""


# Scenario: --quiet with likely and unsure numbers.
# Protects: the list is not printed, but the warning is, and the unsure
# numbers it leaves out are counted.
# A failure means a quiet run hides that numbers are still readable.
def test_warning_printed_when_quiet():
    unsure = FileReport("ref.csv", FileResult(), suspects=[Sighting("99887766", "row 2", "unlabelled")])
    text = printed([*EXAMPLE, unsure], quiet=True)
    assert "NOT replaced" not in text and "*" not in text
    assert "WARNING: 2 likely account numbers and 1 possible SSN are STILL READABLE" in text
    assert text.count("1 long number with no label left unchanged") == 1
    assert printed([unsure], quiet=True).count("1 long number with no label left unchanged") == 1


# Scenario: more numbers in each group than the screen shows.
# Protects: each group stops at SCREEN_ROWS and says how many more there are,
# all of them still readable; the heading and warning give the full total.
# A failure means a long list hides numbers in silence.
def test_screen_list_capped_with_count():
    def many(first, reason, count):
        """count sightings of different numbers."""
        return [Sighting(str(first + n), f"row {n}", reason) for n in range(count)]

    text = printed([FileReport("a.csv", FileResult(), suspects=[
        *many(10000000, "column", SCREEN_ROWS + 7), *many(20000000, "unlabelled", SCREEN_ROWS + 1)])])
    assert f"Likely accounts ({SCREEN_ROWS + 7})" in text and f"Unsure ({SCREEN_ROWS + 1})" in text
    assert "    ...and 7 more, also still readable" in text
    assert "    ...and 1 more, also still readable" in text
    assert text.count("a.csv: row") == 2 * SCREEN_ROWS
    assert f"WARNING: {SCREEN_ROWS + 7} likely account numbers are STILL READABLE" in text


# Scenario: one number in 3, 4 and 25 places.
# Protects: three places are shown, and the count of the others is right, also
# when more places were seen than are kept.
# A failure means the owner thinks a number is in fewer places than it is.
@pytest.mark.parametrize("count, more", [(3, ""), (4, " (+1 more place)"), (25, " (+22 more places)")])
def test_places_shown_and_counted(count, more):
    text = printed([FileReport("a.csv", FileResult(), suspects=[
        Sighting("87654321", f"row {n}", "column") for n in range(1, count + 1)])])
    assert f"   a.csv: row 1; a.csv: row 2; a.csv: row 3{more}\n" in text


# Scenario: a file that failed and one that was skipped, both with a suspected
# number in the name, beside one that was scrubbed.
# Protects: only numbers in files with a scrubbed copy are listed and counted.
# A failure means the warning talks about copies that don't exist.
def test_only_copied_files_count(tmp_path):
    inputs = tmp_path / "in"
    inputs.mkdir()
    (inputs / "Account AB7654321.docx").write_text("not a Word file")
    (inputs / "Account AB7654322.txt").write_text("unsupported")
    (inputs / "ok.csv").write_text("Note\nref 99887766\n")
    settings = tmp_path / "s.ini"
    dictionary = write_dictionary(tmp_path / "accounts.xlsx", SAMPLE_ROWS)
    settings.write_text(f"[paths]\ndictionary = {dictionary}\noutput_folder = {tmp_path / 'out'}\n")
    result = run_module.run_scrub([inputs], load_settings(settings))
    assert [(r.copied, [s.original for s in r.suspects]) for r in result.reports] == [
        (False, ["AB7654321"]), (False, ["AB7654322"]), (True, ["99887766"])]
    assert [s.number for s in result.suspects] == ["99887766"]
    text = format_report(result.reports, header="h", output_folder="out", show_originals=False,
                         suspects=result.suspects)
    assert "Unsure (1)" in text and "WARNING" not in text
    # The list is set off by an empty line, also after a failed file.
    assert "\n\nSuspected account numbers: NOT replaced\n" in printed(
        [EXAMPLE[0], FileReport("bad.docx", error="BadZipFile")])


# Scenario: the --report CSV for the approved example.
# Protects: one row per number and file, after the file rows, with that file's
# places, the kind, the masked number and the reason; in full only when
# originals are shown.
# A failure means the saved report can't be filtered by file, or leaks.
def test_csv_report(tmp_path):
    rows = csv_rows(tmp_path / "r.csv", EXAMPLE)
    column, label = (f"STILL READABLE: {REASON_TEXT[r]}" for r in ("column", "label"))
    assert rows[1:] == [
        ["clients.csv", "row 3, column B", "suspected account", "*****321", "", column],
        ["letter.docx", "body, paragraph 2", "suspected account", "*****321", "", column],
        ["letter.docx", "body, paragraph 5", "suspected account", "*****222", "", label],
        ["notes.csv", "row 8, column A", "possible SSN", "******890", "",
         "STILL READABLE: 9 digits with no label"]]
    assert csv_rows(tmp_path / "full.csv", EXAMPLE, show_originals=True)[1][3] == "87654321"


# Scenario: one number in 30 files, 25 times in the first; and more unsure
# numbers than the CSV holds, with as many likely ones.
# Protects: every file has its row, though the merged entry keeps only 20
# places; a long cell and the cut unsure numbers are counted; likely accounts
# are never cut.
# A failure means the CSV leaves out files or numbers in silence.
def test_csv_report_leaves_nothing_out(tmp_path):
    files = [FileReport("0.csv", FileResult(), suspects=[
        Sighting("87654321", f"row {n}", "column") for n in range(25)])]
    files += [FileReport(f"{n}.csv", FileResult(), suspects=[Sighting("87654321", "row 1", "column")])
              for n in range(1, 30)]
    rows = csv_rows(tmp_path / "r.csv", files)[1:]
    assert [row[0] for row in rows] == [f"{n}.csv" for n in range(30)]
    assert rows[0][1].count("; ") == MAX_PLACES - 1 and rows[0][1].endswith(" (+5 more places)")

    count = MAX_UNSURE_ROWS + 3
    many = [Sighting(str(first + n), "x", reason) for n in range(count)
            for first, reason in ((10000000, "column"), (20000000, "unlabelled"))]
    rows = csv_rows(tmp_path / "many.csv", [FileReport("a.csv", FileResult(), suspects=many)])[1:]
    assert sum(row[2] == "suspected account" for row in rows) == count
    assert sum(row[2] == "long number" and row[0] == "a.csv" for row in rows) == MAX_UNSURE_ROWS
    assert rows[-1] == ["", "", "long number", "", "", "...and 3 more, also still readable"]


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
    items = scrubber.take_suspects()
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
    items = scrubber.take_suspects()
    assert [i.original for i in items] == ["99887766"]


# Scenario: a PDF page with an unlabelled number.
# Protects: PDF page text feeds the list, located by page.
# A failure means unlabelled numbers in PDFs are never listed.
def test_pdf(tmp_path, scrubber):
    document = pymupdf.open()
    document.new_page().insert_text((72, 72), "Reference 99887766 on file.")
    document.save(tmp_path / "in.pdf")
    scrub_pdf(tmp_path / "in.pdf", tmp_path / "out.pdf", scrubber)
    items = scrubber.take_suspects()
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


# Scenario: a number labelled in one file and unlabelled in another, a
# dictionary account, plus an unlabelled number in a file name.
# Protects: the first is one likely entry naming both files, the known account
# isn't listed, and numbers in names are listed and masked too.
# A failure means the list shows numbers that were in fact replaced, leaves
# out a file, or a file name gives a number away.
def test_cli_lists_only_unknown_numbers(tmp_path, capsys):
    code = _run_cli(tmp_path, {
        "a.csv": "note\nsee 87654321\n000012345\n",          # unlabelled here...
        "b.csv": "note\nAccount 87654321\n",      # ...labelled here
        "Ref 55443322.csv": "note\nref 99887766\n",
    }, "--report", str(tmp_path / "r.csv"))
    assert code == 3
    listed = [(r[0], r[1], r[3]) for r in csv.reader((tmp_path / "r.csv").open()) if r[2] == "long number"]
    assert listed == [("Ref *****322.csv", "file name", "*****322"),
                      ("Ref *****322.csv", "row 2, column A (note)", "*****766")]
    likely = [(r[0], r[3]) for r in csv.reader((tmp_path / "r.csv").open()) if r[2] == "suspected account"]
    assert likely == [("a.csv", "*****321"), ("b.csv", "*****321")]
    out = capsys.readouterr().out
    assert "Likely accounts (1)" in out and "a.csv: row 2, column A (note); b.csv: row 2" in out
    assert not any(number in out for number in ("87654321", "99887766", "55443322"))
    assert read_dictionary(tmp_path / "accounts.xlsx") == SAMPLE_ROWS


# Scenario: the CSV report from the command line.
# Protects: --report includes the suspected numbers.
# A failure means the saved report misses the list.
def test_cli_csv_report(tmp_path):
    assert _run_cli(tmp_path, {"a.csv": "note\nref 99887766\n"},
                    "--report", str(tmp_path / "r.csv")) == 0
    rows = list(csv.reader((tmp_path / "r.csv").open()))
    assert ["a.csv", "row 2, column A (note)", "long number", "*****766", "",
            "STILL READABLE: long number with no label"] in rows


# Scenario: a file that fails, then one that succeeds.
# Protects: what was found in a failed file never leaks into the next
# file's list.
# A failure means numbers are listed under the wrong file.
def test_failed_file_does_not_leak_suspects(tmp_path, scrubber):
    job_bad = run_module.Job(tmp_path / "bad.docx", Path("bad.docx"))
    (tmp_path / "bad.docx").write_text("ref 99887766 not a zip")
    report = run_module._scrub_one(job_bad, tmp_path / "stage", scrubber)
    assert report.error and report.suspects == []
    (tmp_path / "ok.csv").write_text("note\nhello\n")
    report = run_module._scrub_one(run_module.Job(tmp_path / "ok.csv", Path("ok.csv")), tmp_path / "stage", scrubber)
    assert report.suspects == []


# ------------------------------------- dictionary accounts inside other numbers
# Scenario: a run over a Word, an Excel and a PDF file, each with a dictionary
# account by itself and once more as part of a longer number.
# Protects: every file is scrubbed, not refused by the safety check; the
# longer number is listed once as likely, without an ID to copy.
# A failure means such files can't be scrubbed at all, or the owner is invited
# to add the wrong number to the dictionary.
def test_account_inside_a_longer_number_in_every_format(make_settings, tmp_path, dictionary_path):
    lines = ["Account 000012345", "ref 000012345-2026"]
    document = docx.Document()
    workbook = openpyxl.Workbook()
    pdf = pymupdf.open()
    page = pdf.new_page()
    for number, line in enumerate(lines, start=1):
        document.add_paragraph(line)
        workbook.active.cell(row=number, column=1, value=line)
        page.insert_text((72, 72 * number), line)
    files = [tmp_path / name for name in ("a.docx", "b.xlsx", "c.pdf")]
    document.save(str(files[0]))
    workbook.save(files[1])
    pdf.save(files[2])
    result = run_module.run_scrub(files, make_settings())
    assert [r.error for r in result.reports] == [None] * 3
    assert result.exit_code == run_module.EXIT_STILL_READABLE
    assert [[r.original for r in report.result.replacements] for report in result.reports] == [
        ["000012345"]] * 3
    [suspect] = result.suspects
    assert (suspect.number, suspect.reason, suspect.count) == ("0000123452026", "contains", 3)
    assert suspect.group == "likely" and suspect.suggested_id == ""


# Scenario: a number labelled as an SSN in one file and as an account in
# another, in both orders, and one whose SSN stands only in a file's name.
# Protects: the account is listed as a possible SSN, with a reason that says
# why and no ID, and the run still gives exit code 3.
# A failure means the owner is invited to put an SSN in the dictionary.
@pytest.mark.parametrize("names", [("a.csv", "b.csv"), ("b.csv", "a.csv")])
def test_ssn_labelled_as_an_account_in_another_file(make_settings, tmp_path, names):
    files = [tmp_path / name for name in names] + [tmp_path / "SSN 234-56-7891.csv"]
    files[0].write_text("Note\nSSN 212345678\n")
    files[1].write_text("Note\nAccount 212345678\nAccount 234567891\nAccount 87654321\n")
    files[2].write_text("Note\nnothing\n")
    result = run_module.run_scrub(files, make_settings())
    assert [(s.number, s.reason, s.group, s.suggested_id) for s in result.suspects] == [
        ("87654321", "label", "likely", "ACCT4"),
        ("212345678", "ssn_elsewhere", "possible_ssn", ""),
        ("234567891", "ssn_elsewhere", "possible_ssn", "")]
    assert result.exit_code == run_module.EXIT_STILL_READABLE
    # Without any likely account it still isn't a clean run.
    files[1].write_text("Note\nAccount 212345678\n")
    assert run_module.run_scrub(files, make_settings()).exit_code == run_module.EXIT_STILL_READABLE
