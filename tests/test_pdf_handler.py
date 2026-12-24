"""
WHAT IS UNDER TEST
    scrubber/handlers/pdf_handler.py: PDF redaction round trips.

HOW IT WORKS
    Each test builds a PDF with PyMuPDF in tmp_path (text pages, form
    fields, sticky notes, bookmarks, properties, image-only pages), scrubs
    it, and re-extracts ALL text from the output to prove the originals are
    gone and the replacements are present. Source bytes are compared before
    and after. The table tests go through run_scrub, because only a whole run
    shows what the second read of a file does once its accounts are known.
"""

from __future__ import annotations

import random

import pymupdf
import pytest

from scrubber.dictionary import AccountDictionary
from scrubber.handlers import pdf_handler
from scrubber.handlers.pdf_handler import _fitting_size, scrub_pdf
from scrubber.run import run_scrub
from scrubber.scrub import Replacement, TextScrubber
from scrubber.settings import load_settings
from tests.conftest import approve, approve_found, draw_table, write_dictionary


@pytest.fixture
def scrubber(make_settings, dictionary_path):
    return TextScrubber(make_settings(), AccountDictionary.load(dictionary_path))


def make_pdf(path, pages, extra=None):
    """Write a PDF with one page per string in pages; extra(doc) may add more."""
    doc = pymupdf.open()
    for text in pages:
        page = doc.new_page()
        page.insert_text((72, 72), text, fontsize=11)
    if extra:
        extra(doc)
    doc.save(path)
    doc.close()
    return path


def all_text(path):
    doc = pymupdf.open(path)
    text = "\n".join(page.get_text() for page in doc)
    doc.close()
    return text


def run(tmp_path, scrubber, source):
    before = source.read_bytes()
    target = tmp_path / "out.pdf"
    result = scrub_pdf(source, target, scrubber)
    assert source.read_bytes() == before  # original never modified
    return target, result


# Scenario: two pages with SSNs, known and new accounts, and other numbers.
# Protects: originals are truly removed (not just covered); replacements
# appear; unrelated text survives; page locations are reported.
# A failure means sensitive data can be copied out of the "scrubbed" PDF.
def test_text_redacted_and_replaced(tmp_path, scrubber):
    source = make_pdf(tmp_path / "in.pdf", [
        "SSN 078-05-1120 and acct 000012345\nCall 555-123-4567",
        "Account Number:\n87654321",
    ])
    run(tmp_path, scrubber, source)
    assert approve(scrubber) == ["87654321"]
    target, result = run(tmp_path, scrubber, source)
    text = all_text(target)
    for original in ("078-05-1120", "000012345", "87654321"):
        assert original not in text
    for replacement in ("XXX-XX-XXXX", "ACCT1", "ACCT4"):
        assert replacement in text
    assert "555-123-4567" in text and "Call" in text
    assert [r.location for r in result.replacements] == ["page 1", "page 1", "page 2"]


# Scenario: a PDF with nothing sensitive.
# Protects: clean PDFs come through readable and unchanged in text.
# A failure means harmless PDFs get damaged.
def test_clean_pdf(tmp_path, scrubber):
    source = make_pdf(tmp_path / "in.pdf", ["Hello world 2024-01-15"])
    target, result = run(tmp_path, scrubber, source)
    assert result.replacements == [] and "Hello world 2024-01-15" in all_text(target)


# Scenario: form fields, a sticky note, bookmarks and properties.
# Protects: text outside the page content is scrubbed too.
# A failure means SSNs survive in form fields, notes or metadata.
def test_fields_notes_bookmarks_properties(tmp_path, scrubber):
    def extra(doc):
        page = doc[0]
        widget = pymupdf.Widget()
        widget.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
        widget.field_name = "Account Number"
        widget.field_value = "000023456"
        widget.rect = pymupdf.Rect(72, 200, 300, 220)
        page.add_widget(widget)
        page.add_text_annot((72, 300), "SSN 123-45-6789")
        doc.set_toc([[1, "Acct 000012345", 1]])
        doc.set_metadata({"title": "SSN 078-05-1120", "author": "Pat"})

    source = make_pdf(tmp_path / "in.pdf", ["Cover"], extra)
    target, result = run(tmp_path, scrubber, source)
    doc = pymupdf.open(target)
    assert next(doc[0].widgets()).field_value == "ACCT2"
    assert next(doc[0].annots()).info["content"] == "SSN XXX-XX-XXXX"
    assert doc.get_toc()[0][1] == "Acct ACCT1"
    assert doc.metadata["title"] == "SSN XXX-XX-XXXX" and doc.metadata["author"] == "Pat"
    doc.close()
    raw = target.read_bytes()
    for original in (b"000023456", b"123-45-6789", b"000012345", b"078-05-1120"):
        assert original not in raw
    locations = {r.location for r in result.replacements}
    assert {"page 1, form field 'Account Number'", "page 1, comment content", "bookmarks",
            "document properties (title)"} <= locations


def _image_page(doc):
    page = doc.new_page()
    pixmap = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 20, 20), False)
    pixmap.clear_with(200)
    page.insert_image(pymupdf.Rect(0, 0, 100, 100), pixmap=pixmap)


# Scenario: a scanned PDF (image pages only, no text).
# Protects: it is skipped, not copied, so unscrubbed data never reaches the
# output folder.
# A failure means scanned SSNs land in the "scrubbed" folder.
def test_image_only_pdf_skipped(tmp_path, scrubber):
    doc = pymupdf.open()
    _image_page(doc)
    source = tmp_path / "scan.pdf"
    doc.save(source)
    target, result = run(tmp_path, scrubber, source)
    assert result.skipped == "image-only PDF (needs OCR)"
    assert not target.exists()


# Scenario: text pages mixed with one scanned page.
# Protects: the file is scrubbed and the scanned page is named in a warning.
# A failure means users aren't told a page wasn't checked.
def test_mixed_pdf_warns(tmp_path, scrubber):
    source = make_pdf(tmp_path / "in.pdf", ["SSN 078-05-1120"], _image_page)
    target, result = run(tmp_path, scrubber, source)
    assert result.warnings == ["page 2 is a scanned image with no text; it was NOT scrubbed"]
    assert "078-05-1120" not in all_text(target)


# Scenario: a password-protected PDF.
# Protects: it is refused instead of producing an unreadable output.
# A failure means a crash or an unscrubbed copy.
def test_password_pdf_refused(tmp_path, scrubber):
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), "SSN 078-05-1120")
    source = tmp_path / "locked.pdf"
    doc.save(source, encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="pw", owner_pw="pw")
    with pytest.raises(ValueError, match="password-protected"):
        scrub_pdf(source, tmp_path / "out.pdf", scrubber)


# Scenario: the post-save check finds an original still readable.
# Protects: an unsafe output is deleted and an error raised.
# A failure means a broken redaction would ship silently.
def test_verify_deletes_unsafe_output(tmp_path):
    target = make_pdf(tmp_path / "out.pdf", ["SSN 078-05-1120 and 9123456"])
    record = Replacement("ssn", "078-05-1120", "XXX-XX-XXXX", "page 1")
    with pytest.raises(ValueError, match="still readable"):
        pdf_handler._verify(target, [record], 6)
    assert not target.exists()


# Scenario: a removed number's digits appear inside a longer number.
# Protects: the check matches whole numbers only (no false alarms).
# A failure means valid outputs are deleted.
def test_verify_whole_numbers_only(tmp_path):
    target = make_pdf(tmp_path / "out.pdf", ["Order 90000123456 and zip 12345"])
    pdf_handler._verify(target, [Replacement("account", "000012345", "ACCT1", "page 1")], 6)
    assert target.exists()


# Scenario: replacement text wider than the box it replaces.
# Protects: the font shrinks so the replacement isn't silently dropped.
# A failure means redacted areas show no replacement text.
def test_fitting_size():
    rect = pymupdf.Rect(0, 0, 20, 10)
    assert _fitting_size("XXX-XX-XXXX", rect, 11) < 11
    assert _fitting_size("A", pymupdf.Rect(0, 0, 100, 10), 11) == 11
    assert _fitting_size("", rect, 0) == 8


# Scenario: a link address, a comment's author and subject, XMP metadata and
# an attached file, each holding an SSN.
# Protects: side channels are scrubbed (links, comment fields, XMP) or named
# in a warning (attachments), and the check reads them all.
# A failure means SSNs survive in parts of the PDF a reader never sees.
def test_side_channels(tmp_path, scrubber):
    def extra(doc):
        page = doc[0]
        page.insert_link({"kind": pymupdf.LINK_URI, "from": pymupdf.Rect(72, 100, 200, 120),
                          "uri": "https://x/?ssn=345-67-8901"})
        annot = page.add_text_annot((72, 300), "note")
        annot.set_info(title="SSN 678-90-1234", subject="acct 000023456")
        annot.update()
        doc.set_xml_metadata('<x:xmpmeta xmlns:x="adobe:ns:meta/"><d>SSN 567-89-0123</d></x:xmpmeta>')
        doc.embfile_add("attached.txt", b"SSN 456-78-9012")

    source = make_pdf(tmp_path / "in.pdf", ["Cover"], extra)
    target, result = run(tmp_path, scrubber, source)
    doc = pymupdf.open(target)
    assert doc[0].get_links()[0]["uri"] == "https://x/?ssn=XXX-XX-XXXX"
    info = next(doc[0].annots()).info
    assert info["title"] == "SSN XXX-XX-XXXX" and info["subject"] == "acct ACCT2"
    assert "567-89-0123" not in doc.get_xml_metadata()
    doc.close()
    assert "1 attached file(s) inside the PDF were NOT scrubbed" in result.warnings


# Scenario: a text page that also holds a picture.
# Protects: users are told the picture wasn't checked.
# A failure means a scanned card under a typed header goes unmentioned.
def test_picture_on_text_page_warns(tmp_path, scrubber):
    def extra(doc):
        pixmap = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 20, 20), False)
        pixmap.clear_with(200)
        doc[0].insert_image(pymupdf.Rect(300, 300, 400, 400), pixmap=pixmap)

    source = make_pdf(tmp_path / "in.pdf", ["Header text"], extra)
    _, result = run(tmp_path, scrubber, source)
    assert result.warnings == ["page 1 has picture(s) that were not checked (needs OCR)"]


# Scenario: a form field whose NAME holds an SSN.
# Protects: field names are scrubbed and checked like values.
# A failure means the SSN stays in the PDF and is printed in the report.
def test_form_field_name_scrubbed(tmp_path, scrubber):
    document = pymupdf.open()
    page = document.new_page()
    page.insert_text((72, 72), "Form")
    widget = pymupdf.Widget()
    widget.field_name = "SSN 123-45-6789"
    widget.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
    widget.field_value = "hello"
    widget.rect = pymupdf.Rect(72, 100, 300, 120)
    page.add_widget(widget)
    source, target = tmp_path / "in.pdf", tmp_path / "out.pdf"
    document.save(source)
    result = scrub_pdf(source, target, scrubber)
    assert [r.location for r in result.replacements] == ["page 1, form field name"]
    assert b"123-45-6789" not in target.read_bytes()
    with pymupdf.open(target) as out:
        assert [w.field_name for w in out[0].widgets()] == ["SSN XXX-XX-XXXX"]


# ------------------------------------------- whole runs over PDF pages
def scrub_run(folder, source, mode="dictionary", known=(), out="out"):
    """Scrub one PDF with run_scrub, as a person does; return (output, rows).

    The accounts that runs over it list are approved first, so the last run
    knows them all. scrub_pdf alone doesn't show what that changes.

    known  accounts put in the dictionary first (if it doesn't exist yet)
    rows   the numbers approved: what the tool took for new accounts
    """
    dictionary = folder / "run-accounts.xlsx"
    if not dictionary.exists():
        write_dictionary(dictionary, [("000012345", "ACC001")]
                         + [(number, f"KN{n}") for n, number in enumerate(known)])
    settings_path = folder / "run.ini"
    settings_path.write_text(
        f"[paths]\ndictionary = {dictionary.name}\noutput_folder = {out}\n"
        f"[accounts]\nmode = {mode}\nbackup_dictionary = no\n", encoding="utf-8")
    rows = approve_found([source], load_settings(settings_path))
    done = run_scrub([source], load_settings(settings_path))
    assert done.exit_code == 0, (done.error, [r.error for r in done.reports])
    return folder / out / source.name, rows


def assert_second_scrub_changes_nothing(folder, scrubbed, mode="dictionary"):
    """Scrub an output again, with the same dictionary: nothing may change."""
    again, rows = scrub_run(folder, scrubbed, mode, out="again")
    assert rows == []
    assert sorted(all_text(again).split()) == sorted(all_text(scrubbed).split())


# Scenario: lines whose replacement text the PDF stores apart from the line
# it is drawn in: in the middle, at the start, two in one row, and sideways.
# Protects: a scrubbed page is read in the order a person sees.
# A failure means a second scrub takes an order number for an account.
def test_replacements_read_where_drawn(tmp_path, scrubber):
    document = pymupdf.open()
    page = document.new_page()
    # Drawn last to first, as a redacted page stores them.
    page.insert_text((60, 80), "Transfer to acct", fontsize=10)
    page.insert_text((190, 80), "ref 99887766", fontsize=10)
    page.insert_text((60, 120), "Paid", fontsize=10)
    page.insert_text((60, 160), "Closed", fontsize=10)
    page.insert_text((200, 200), "99887755", fontsize=10)
    for left, top in ((150, 80), (90, 120), (140, 120), (60, 200)):
        page.insert_text((left, top), "ACCT4", fontsize=10)
    page.insert_text((400, 300), "ACCT4", fontsize=10, rotate=90)
    chars, directions = pdf_handler._page_chars(page, scrubber.is_own_replacement)
    read = [" ".join(line.split()) for line in "".join(c[0] for c in chars).splitlines()]
    assert read[0].startswith("Transfer to acct ACCT4") and "Paid ACCT4 ACCT4" in read
    assert read.index("99887755") == read.index("Closed") + 2  # its ID is in between
    assert "ACCT4" in read  # the sideways one stays a line of its own
    assert {(round(x), round(y)) for x, y in directions.values()} == {(1, 0), (0, -1)}


# Tables with accounts (66...) and look-alikes (77..., 1250000), as
# (rows, column positions). "Account Number" is never the last heading: then
# the older "nearest word" rule already takes the first number of the row
# below it, whatever that number is.
THREE, FOUR = (60, 210, 360), (60, 180, 310, 440)
TABLES = {
    "order": ([("Date", "Account Number", "Order No"),
               ("01/02/2026", "66001122", "77001122"),
               ("01/03/2026", "66001133", "77001133")], THREE),
    "amount": ([("Date", "Account Number", "Amount"),
                ("01/02/2026", "66001122", "$5.00"),
                ("01/03/2026", "66001133", "1250000")], THREE),
    "reference_first": ([("Date", "Reference", "Account Number", "Order No"),
                         ("01/02/2026", "77005511", "66001122", "77001122"),
                         ("01/03/2026", "77005522", "66001133", "77001133")], FOUR),
    "order_first": ([("Date", "Order No", "Account Number", "Amount"),
                     ("01/02/2026", "77001122", "66001122", "$5.00"),
                     ("01/03/2026", "77001133", "66001133", "1250000")], FOUR),
    "account_first": ([("Account Number", "Order No", "Amount"),
                       ("66001122", "77001122", "$5.00"),
                       ("66001133", "77001133", "1250000")], THREE),
    "check": ([("Account Number", "Check No"),
               ("66001122", "100392"), ("66001133", "100393")], THREE),
    "two_accounts": ([("Date", "From Account", "To Account", "Order No"),
                      ("01/02/2026", "66001122", "66001133", "77001122"),
                      ("01/03/2026", "66001133", "66001122", "77001133")], FOUR),
}
ACCOUNTS = ["66001122", "66001133"]


def table_pdf(path, rows, columns, align=""):
    """Write a one-page PDF holding a title and one table."""
    document = pymupdf.open()
    page = document.new_page()
    page.insert_text((60, 50), "Statement", fontsize=14)
    draw_table(page, rows, columns, top=100, align=align)
    document.save(path)
    document.close()
    return path


# Scenario: tables with accounts beside orders, references, checks and plain
# amounts, scrubbed by a whole run, with the accounts new or known before.
# Protects: exactly the new accounts are listed as likely; once approved,
# every account is replaced and nothing else is; scrubbing the copy again changes nothing.
# A failure means accounts go unlisted, or the owner is offered an order
# number, which would be replaced in every later file.
@pytest.mark.parametrize("mode", ["dictionary", "last3"])
@pytest.mark.parametrize("known", [False, True], ids=["new", "known"])
@pytest.mark.parametrize("name", TABLES)
def test_tables_through_run_scrub(tmp_path, name, known, mode):
    rows, columns = TABLES[name]
    source = table_pdf(tmp_path / "in.pdf", rows, columns)
    scrubbed, added = scrub_run(tmp_path, source, mode, known=ACCOUNTS if known else ())
    words = all_text(scrubbed).split()
    for text in " ".join(cell for row in rows for cell in row).split():
        assert (text in words) == (text not in ACCOUNTS), text
    assert sorted(added) == ([] if known else ACCOUNTS)
    assert_second_scrub_changes_nothing(tmp_path, scrubbed, mode)


# Scenario: the same known and new account next to each other in a sentence,
# with only a space in between.
# Protects: the number after a known account is left alone.
# A failure means a value beside any known account is called a likely one.
def test_number_beside_a_known_account(tmp_path):
    source = make_pdf(tmp_path / "in.pdf", ["Paid 66001122 77001133"])
    scrubbed, added = scrub_run(tmp_path, source, known=ACCOUNTS)
    assert added == [] and "77001133" in all_text(scrubbed)


# Scenario: one table with an account, an account with letters and a plain
# SSN in their own columns.
# Protects: each kind is found by its heading and replaced as that kind.
# A failure means one of them stays readable, or an SSN is listed as an account.
def test_table_values_under_headings(tmp_path, scrubber):
    source = table_pdf(tmp_path / "in.pdf", [
        ("Date", "SSN", "Account Number", "Order No"),
        ("01/02/2026", "212345678", "66001122", "77001122"),
        ("01/03/2026", "212345679", "QX7654321", "77001133")], FOUR)
    run(tmp_path, scrubber, source)
    assert approve(scrubber) == ["66001122", "QX7654321"]
    target, result = run(tmp_path, scrubber, source)
    assert [(r.kind, r.original) for r in result.replacements] == [
        ("ssn", "212345678"), ("account", "66001122"),
        ("ssn", "212345679"), ("account", "QX7654321")]
    text = all_text(target)
    assert "77001122" in text and "77001133" in text and "ACCT5" in text


# Scenario: phone-shaped text and a next page without headings.
# Protects: what can't be judged is listed for review, not replaced and not
# passed over in silence.
# A failure means the user never hears about an account that was missed.
def test_unsure_values_are_listed(tmp_path, scrubber):
    document = pymupdf.open()
    draw_table(document.new_page(), [("Date", "Account Number", "Order No"),
                                     ("01/02/2026", "555-123-4567", "None")], THREE)
    draw_table(document.new_page(), [("01/03/2026", "66001133", "None")], THREE)
    source = tmp_path / "in.pdf"
    document.save(source)
    scrubber.start_suspects()
    _, result = run(tmp_path, scrubber, source)
    assert result.replacements == []
    listed = {(item.original, item.location) for item in scrubber.take_suspects()}
    assert {("555-123-4567", "page 1"), ("66001133", "page 2")} <= listed


# Scenario: replacements in the middle of a line, and two in one row before
# an order number, scrubbed twice by whole runs in both modes.
# Protects: a scrubbed PDF is stable: nothing more is found in it.
# A failure means running the tool again damages files.
@pytest.mark.parametrize("mode", ["dictionary", "last3"])
@pytest.mark.parametrize("rows", [
    [("Transfer to acct 70023456 ref 99887766",)],
    [("Account Number", "Account Number", "Order No"), ("66001122", "66001133", "77001122")],
    [("Date", "Account Number", "SSN", "Check No"), ("01/02/2026", "66001122", "212345678", "100392")],
], ids=["line", "two_in_a_row", "account_and_ssn"])
def test_second_scrub_changes_nothing(tmp_path, rows, mode):
    source = table_pdf(tmp_path / "in.pdf", rows, FOUR)
    scrubbed, _ = scrub_run(tmp_path, source, mode)
    words = all_text(scrubbed).split()
    assert not {"70023456", "66001122", "66001133", "212345678"} & set(words)
    assert {"99887766", "77001122", "100392"} & set(words)
    assert_second_scrub_changes_nothing(tmp_path, scrubbed, mode)


# Scenario: 40 made-up tables: random columns, order, alignment and values.
# Protects: the planted accounts, and nothing else (but see the note below), are
# listed as likely and replaced once approved, and every SSN is replaced, whatever the layout; a
# second scrub finds nothing.
# A failure means some table layout still leaks numbers.
@pytest.mark.parametrize("seed", range(40))
def test_random_tables(tmp_path, seed):
    rng = random.Random(seed)
    accounts, ssns = [], []

    def account():
        """A new account number of 8, 10 or 12 digits."""
        length = rng.choice([8, 10, 12])
        accounts.append(str(rng.randrange(10 ** (length - 1), 10 ** length)))
        return accounts[-1]

    def ssn():
        """A plain 9-digit number that is a possible SSN."""
        ssns.append(f"2{rng.randrange(100):02d}4{rng.randrange(1, 10)}{rng.randrange(1, 10000):04d}")
        return ssns[-1]

    values = {
        "Account Number": account, "SSN": ssn,
        "Order No": lambda: f"77{rng.randrange(10 ** 6):06d}",
        "Amount": lambda: rng.choice(["$25.00", "1250000"]),
        "Statement Date": lambda: f"01/{rng.randrange(1, 29):02d}/2026",
        "Notes": lambda: rng.choice(["Transfer", "N/A", "Closed"]),
    }
    others = rng.sample(["Order No", "Amount", "Statement Date", "Notes"], 2)
    # The last heading is never a number to replace (see TABLES).
    front = ["Account Number", "SSN", others[0]]
    rng.shuffle(front)
    headings = [*front, others[1]]
    rows = [headings] + [[values[h]() for h in headings] for _ in range(rng.randint(1, 8))]
    align = "".join(rng.choice("lrc") for _ in headings)
    columns = [50 + 130 * n + {"l": 0, "r": 90, "c": 45}[side] for n, side in enumerate(align)]
    source = table_pdf(tmp_path / "in.pdf", rows, columns, align)

    scrubbed, approved = scrub_run(tmp_path, source)
    # Exactly the accounts were offered: no order number, amount or SSN. One
    # known limit: the page is read as one text, so the first cell below the
    # headings follows the last of them, and "Account Number" there labels it.
    assert set(accounts) <= set(approved)
    assert set(approved) - set(accounts) <= {rows[1][0]} - set(ssns)
    assert not {*accounts, *ssns} & set(all_text(scrubbed).split())
    assert_second_scrub_changes_nothing(tmp_path, scrubbed)


# Scenario: "Accounts:" with three numbers in separate cells of one row, and
# the same numbers under each other and separated by commas.
# Protects: across cells only the first counts as labelled and the rest are
# listed as unsure; lists down the page and with commas count in full.
# A failure means a row of other values is taken for a list of accounts, or
# a real list is missed.
def test_accounts_label_before_a_row(tmp_path, scrubber):
    numbers = ("66001122", "66001133", "66001144")
    pages = {"row": [("Accounts:", *numbers)],
             "down": [("Accounts:",)] + [(n,) for n in numbers],
             "commas": [("Accounts: " + ", ".join(numbers),)]}
    for name, expected in (("row", numbers[:1]), ("down", numbers), ("commas", numbers)):
        source = table_pdf(tmp_path / f"{name}.pdf", pages[name], FOUR)
        scrubber.start_suspects()
        _, result = run(tmp_path, scrubber, source)
        assert result.replacements == []
        found = {item.original: item.reason for item in scrubber.take_suspects()}
        assert set(found) == set(numbers), name
        assert tuple(n for n in numbers if found[n] in ("label", "list")) == expected, name


# Scenario: a file that was never scrubbed holds a line reading just like one
# of our replacements, right of a label or left of the number under that
# label. Label and number are close enough to be one block of text.
# Protects: that line is not moved in between, so the labelled number is
# listed, alone, and replaced once approved, and a second scrub is stable.
# A failure means a labelled account isn't listed as one.
@pytest.mark.parametrize("mode", ["dictionary", "last3"])
@pytest.mark.parametrize("look_alike", ["ACCT4", "XXX-XX-XXXX"])
@pytest.mark.parametrize("left, place", [(60, (210, 80)), (210, (60, 91.5))],
                         ids=["right_of_label", "left_of_number"])
def test_label_kept_with_its_number(tmp_path, left, place, look_alike, mode):
    document = pymupdf.open()
    page = document.new_page()
    page.insert_text((left, 80), "Account Number", fontsize=10)
    page.insert_text((left, 91.5), "66001122", fontsize=10)
    page.insert_text(place, look_alike, fontsize=10)
    source = tmp_path / "in.pdf"
    document.save(source)
    scrubbed, added = scrub_run(tmp_path, source, mode)
    assert "66001122" not in all_text(scrubbed) and look_alike in all_text(scrubbed)
    assert added == ["66001122"]
    assert_second_scrub_changes_nothing(tmp_path, scrubbed, mode)


# Scenario: tight lists that the PDF stores column by column: accounts with
# names to their left, and accounts with order numbers to their right.
# Protects: a list under "Accounts:" goes on down its column, whatever stands
# beside it, and never runs into the next column.
# A failure means only the first account of a list is listed as likely, or the
# order numbers beside it are.
@pytest.mark.parametrize("mode", ["dictionary", "last3"])
@pytest.mark.parametrize("stored_columns", [
    [["Accounts:", "Main", "Joint"], ["66001122", "66001133", "66001144"]],
    [["Accounts:", "66001122", "66001133", "66001144"], ["", "77001122", "77001133", "77001144"]],
], ids=["names_left", "orders_right"])
def test_list_down_a_column(tmp_path, stored_columns, mode):
    document = pymupdf.open()
    page = document.new_page()
    for left, texts in zip((60, 210), stored_columns):
        # 11.5 pt rows: close enough to be stored as one block per column.
        draw_table(page, [(text,) for text in texts], (left,), pitch=11.5)
    source = tmp_path / "in.pdf"
    document.save(source)
    scrubbed, added = scrub_run(tmp_path, source, mode)
    accounts = ["66001122", "66001133", "66001144"]
    assert added == accounts
    assert not set(accounts) & set(all_text(scrubbed).split())
    # The order numbers, in the case that has them, are still there.
    orders = {text for text in stored_columns[1] if text.startswith("77")}
    assert orders <= set(all_text(scrubbed).split())
    assert_second_scrub_changes_nothing(tmp_path, scrubbed, mode)
