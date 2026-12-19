"""
WHAT IS UNDER TEST
    scrubber/handlers/pdf_handler.py: PDF redaction round trips.

HOW IT WORKS
    Each test builds a PDF with PyMuPDF in tmp_path (text pages, form
    fields, sticky notes, bookmarks, properties, image-only pages), scrubs
    it, and re-extracts ALL text from the output to prove the originals are
    gone and the replacements are present. Source bytes are compared before
    and after.
"""

from __future__ import annotations

import pymupdf
import pytest

from scrubber.dictionary import AccountDictionary
from scrubber.handlers import pdf_handler
from scrubber.handlers.pdf_handler import _fitting_size, scrub_pdf
from scrubber.scrub import Replacement, TextScrubber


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
    target, result = run(tmp_path, scrubber, source)
    text = all_text(target)
    for original in ("078-05-1120", "000012345", "87654321"):
        assert original not in text
    for replacement in ("XXX-XX-XXXX", "ACCT0001", "ACCT0004"):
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
    assert next(doc[0].widgets()).field_value == "ACCT0002"
    assert next(doc[0].annots()).info["content"] == "SSN XXX-XX-XXXX"
    assert doc.get_toc()[0][1] == "Acct ACCT0001"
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
    pdf_handler._verify(target, [Replacement("account", "000012345", "ACCT0001", "page 1")], 6)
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
    assert info["title"] == "SSN XXX-XX-XXXX" and info["subject"] == "acct ACCT0002"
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
