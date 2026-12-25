"""
WHAT IS UNDER TEST
    scrubber/handlers/word_handler.py: .docx round trips.

HOW IT WORKS
    Each test builds a document with python-docx in tmp_path (runs with
    different formatting, tables, headers/footers, comments, properties, and
    hand-made XML for tracked deletions and text boxes), scrubs it, and checks
    the output two ways: through python-docx (what a reader sees) and by
    searching the raw XML of every zip part (proof nothing is hidden).
"""

from __future__ import annotations

import zipfile

import docx
import pytest
from docx.oxml import OxmlElement
from docx.oxml.ns import qn

from scrubber.dictionary import AccountDictionary
from scrubber.handlers import office_zip
from scrubber.handlers.word_handler import _apply, _Piece, scrub_docx
from scrubber.scrub import TextScrubber
from tests.conftest import approve, write_dictionary, zip_text


@pytest.fixture
def scrubber(make_settings, dictionary_path):
    return TextScrubber(make_settings(), AccountDictionary.load(dictionary_path))


def run(tmp_path, scrubber, document):
    """Save document as in.docx, scrub to out.docx; return (out doc, result, out path)."""
    source, target = tmp_path / "in.docx", tmp_path / "out.docx"
    document.save(source)
    before = source.read_bytes()
    result = scrub_docx(source, target, scrubber)
    assert source.read_bytes() == before  # original never modified
    return docx.Document(target), result, target


def run_approved(tmp_path, scrubber, document):
    """Run, approve the accounts it lists, and run again; return that result."""
    run(tmp_path, scrubber, document)
    approve(scrubber)
    return run(tmp_path, scrubber, document)


# Scenario: a number split across bold and plain runs.
# Protects: split numbers are caught; formatting of other runs is kept.
# A failure means account numbers survive whenever Word splits them.
def test_number_split_across_runs(tmp_path, scrubber):
    d = docx.Document()
    p = d.add_paragraph("Account ")
    p.add_run("0000").bold = True
    p.add_run("12345")
    p.add_run(" is closed.").italic = True
    out, result, path = run(tmp_path, scrubber, d)
    para = out.paragraphs[0]
    assert para.text == "Account ACCT1 is closed."
    assert para.runs[1].bold and para.runs[1].text == "ACCT1"
    assert para.runs[3].italic
    assert "000012345" not in zip_text(path) and "12345" not in zip_text(path)
    assert result.replacements[0].location == "body, paragraph 1"


# Scenario: two findings in one paragraph, across several runs.
# Protects: positions stay right when several replacements are applied.
# A failure means text gets shuffled or partly deleted.
def test_several_findings_one_paragraph(tmp_path, scrubber):
    d = docx.Document()
    p = d.add_paragraph("SSN 078-")
    p.add_run("05-1120 and acct 0000")
    p.add_run("23456 end")
    out, _, _ = run(tmp_path, scrubber, d)
    assert out.paragraphs[0].text == "SSN XXX-XX-XXXX and acct ACCT2 end"


# Scenario: a table with an "Account Number" header column.
# Protects: header hints, table locations, and untouched other cells.
# A failure means account columns in Word tables survive.
def test_table_header_hint(tmp_path, scrubber):
    d = docx.Document()
    table = d.add_table(rows=3, cols=2)
    table.cell(0, 0).text, table.cell(0, 1).text = "Name", "Account Number"
    table.cell(1, 0).text, table.cell(1, 1).text = "Ann", "87654321"
    table.cell(2, 0).text, table.cell(2, 1).text = "87654321", "12345"
    out, result, _ = run_approved(tmp_path, scrubber, d)
    t = out.tables[0]
    assert t.cell(1, 1).text == "ACCT4"
    assert t.cell(2, 1).text == "ACCT1"
    # Same number in the Name column is now known, so it is replaced too.
    assert t.cell(2, 0).text == "ACCT4"
    assert result.replacements[0].location == "body, table 1, row 2, cell 2"


# Scenario: headers, footers, a comment and document properties.
# Protects: text outside the body is scrubbed too.
# A failure means SSNs survive in headers, footers, comments or metadata.
def test_headers_footers_comments_properties(tmp_path, scrubber):
    d = docx.Document()
    para = d.add_paragraph("Body")
    d.sections[0].header.paragraphs[0].text = "SSN 078-05-1120"
    d.sections[0].footer.paragraphs[0].text = "acct 000012345"
    d.add_comment(para.runs, text="SSN 123-45-6789", author="Pat")
    d.core_properties.title = "Statement for acct 000023456"
    out, result, path = run(tmp_path, scrubber, d)
    assert out.sections[0].header.paragraphs[0].text == "SSN XXX-XX-XXXX"
    assert out.sections[0].footer.paragraphs[0].text == "acct ACCT1"
    assert out.core_properties.title == "Statement for acct ACCT2"
    raw = zip_text(path)
    for original in ("078-05-1120", "000012345", "123-45-6789", "000023456"):
        assert original not in raw
    locations = {r.location for r in result.replacements}
    assert {"header1, paragraph 1", "footer1, paragraph 1", "comments, paragraph 1",
            "docProps/core.xml"} <= locations


# Scenario: a tracked deletion that still holds an SSN.
# Protects: deleted-but-tracked text is scrubbed (it is still in the file).
# A failure means "deleted" SSNs can be recovered from the scrubbed file.
def test_tracked_deletion(tmp_path, scrubber):
    d = docx.Document()
    p = d.add_paragraph("Kept ")
    deletion = OxmlElement("w:del")
    deletion.set(qn("w:id"), "1")
    deletion.set(qn("w:author"), "x")
    run_el = OxmlElement("w:r")
    deleted = OxmlElement("w:delText")
    deleted.text = "SSN 078-05-1120"
    run_el.append(deleted)
    deletion.append(run_el)
    p._p.append(deletion)
    _, _, path = run(tmp_path, scrubber, d)
    assert "078-05-1120" not in zip_text(path)


# Scenario: a paragraph nested inside another (text box).
# Protects: inner paragraphs are scrubbed once, as their own text.
# A failure means text-box content is skipped or scrambled.
def test_nested_paragraph(tmp_path, scrubber):
    d = docx.Document()
    outer = d.add_paragraph("Outer acct 000012345 ")
    box = OxmlElement("w:txbxContent")
    inner = OxmlElement("w:p")
    inner_run = OxmlElement("w:r")
    inner_text = OxmlElement("w:t")
    inner_text.text = "Inner SSN 078-05-1120"
    inner_run.append(inner_text)
    inner.append(inner_run)
    box.append(inner)
    holder = OxmlElement("w:r")
    holder.append(box)
    outer._p.append(holder)
    _, result, path = run(tmp_path, scrubber, d)
    raw = zip_text(path)
    assert "Outer acct ACCT1" in raw and "Inner SSN XXX-XX-XXXX" in raw
    assert len(result.replacements) == 2


# Scenario: a document with nothing sensitive (python-docx's template, which
# includes a page-1 thumbnail picture).
# Protects: untouched parts are copied byte-for-byte; only the thumbnail and
# its relationship are removed.
# A failure means needless rewrites, or a picture of the original first
# page shipping in the output.
def test_clean_document_parts_identical(tmp_path, scrubber):
    d = docx.Document()
    d.add_paragraph("Nothing to see. Call 555-123-4567.")
    _, result, path = run(tmp_path, scrubber, d)
    assert result.replacements == [] and result.warnings == []
    with zipfile.ZipFile(tmp_path / "in.docx") as a, zipfile.ZipFile(path) as b:
        assert "docProps/thumbnail.jpeg" in a.namelist()
        assert b.namelist() == [n for n in a.namelist() if n != "docProps/thumbnail.jpeg"]
        assert b"thumbnail" not in b.read("_rels/.rels")
        assert all(a.read(n) == b.read(n) for n in b.namelist() if n != "_rels/.rels")
    docx.Document(path)  # still opens


# Scenario: an XML part with an entity-expansion ("billion laughs") payload.
# Protects: entities are never expanded.
# A failure means a malicious file could exhaust memory.
def test_xml_entities_not_expanded(tmp_path, scrubber):
    d = docx.Document()
    d.add_paragraph("x")
    source = tmp_path / "in.docx"
    d.save(source)
    evil = (b'<?xml version="1.0"?><!DOCTYPE w:document [<!ENTITY a "SSN 078-05-1120">]>'
            b'<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            b"<w:body><w:p><w:r><w:t>&a;</w:t></w:r></w:p></w:body></w:document>")
    patched = tmp_path / "evil.docx"
    with zipfile.ZipFile(source) as zin, zipfile.ZipFile(patched, "w") as zout:
        for info in zin.infolist():
            zout.writestr(info, evil if info.filename == "word/document.xml" else zin.read(info))
    result = scrub_docx(patched, tmp_path / "out.docx", scrubber)
    assert result.replacements == []  # entity left as a reference, never expanded


# Scenario: a zip entry claiming a huge uncompressed size.
# Protects: oversized parts are refused before being read.
# A failure means a zip bomb could exhaust memory.
def test_oversized_part_refused(tmp_path, scrubber, monkeypatch):
    d = docx.Document()
    d.add_paragraph("x")
    monkeypatch.setattr(office_zip, "MAX_ENTRY_BYTES", 10)
    with pytest.raises(ValueError, match="too large"):
        run(tmp_path, scrubber, d)


# Scenario: _apply with a replacement spanning three pieces, an empty piece
# and a marker (non-breaking hyphen) in the middle.
# Protects: the splice logic in isolation, including marker removal.
# A failure means text is lost or duplicated around replacements.
def test_apply_spans_pieces():
    paragraph = OxmlElement("w:p")
    run_el = OxmlElement("w:r")
    paragraph.append(run_el)
    elements = []
    for tag, text in [("w:t", "ab12"), ("w:t", ""), ("w:noBreakHyphen", None),
                      ("w:t", "34"), ("w:t", "56cd")]:
        element = OxmlElement(tag)
        if text is not None:
            element.text = text
        run_el.append(element)
        elements.append(element)
    pieces = [_Piece(e) for e in elements]
    _apply(pieces, [(2, 9, "X", None)])
    assert "".join(t.text or "" for t in paragraph.iter(qn("w:t"))) == "abXcd"
    assert not list(paragraph.iter(qn("w:noBreakHyphen")))


def _paragraph_xml(d, inner_xml):
    """Append a paragraph built from raw WordprocessingML run XML."""
    from docx.oxml import parse_xml
    ns = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
    d.element.body.append(parse_xml(f"<w:p {ns}>{inner_xml}</w:p>"))


def _add_parts(path, parts):
    """Rewrite a .docx adding or replacing zip parts {name: bytes}."""
    data = {}
    with zipfile.ZipFile(path) as zin:
        infos = zin.infolist()
        data = {i.filename: zin.read(i) for i in infos}
    data.update(parts)
    with zipfile.ZipFile(path, "w") as zout:
        for name, content in data.items():
            zout.writestr(name, content)


# Scenario: a label and number separated by a tab or a line break, and an
# SSN written with Word's non-breaking hyphens.
# Protects: markers read as space/newline/hyphen, so the number isn't glued
# to the label.
# A failure means the most common form layout ("SSN<tab>number") leaks.
def test_tabs_breaks_and_nonbreaking_hyphens(tmp_path, scrubber):
    d = docx.Document()
    _paragraph_xml(d, "<w:r><w:t>Employee SSN</w:t><w:tab/><w:t>345-67-8901</w:t></w:r>")
    _paragraph_xml(d, "<w:r><w:t>Account Number</w:t><w:br/><w:t>98765432</w:t></w:r>")
    _paragraph_xml(d, "<w:r><w:t>456</w:t><w:noBreakHyphen/><w:t>78</w:t>"
                      "<w:noBreakHyphen/><w:t>9012</w:t></w:r>")
    _, result, path = run_approved(tmp_path, scrubber, d)
    raw = zip_text(path)
    assert "345-67-8901" not in raw and "98765432" not in raw and ">9012<" not in raw
    assert len(result.replacements) == 3


# Scenario: a tracked change that replaces one SSN with another.
# Protects: both the deleted and the inserted SSN are scrubbed.
# A failure means "deleted" SSNs (or new ones) survive tracked changes.
def test_tracked_replacement(tmp_path, scrubber):
    d = docx.Document()
    _paragraph_xml(d, '<w:r><w:t xml:space="preserve">SSN: </w:t></w:r>'
                      '<w:del w:id="1" w:author="x"><w:r><w:delText>123-45-6789</w:delText></w:r></w:del>'
                      '<w:ins w:id="2" w:author="x"><w:r><w:t>234-56-7890</w:t></w:r></w:ins>')
    _, result, path = run(tmp_path, scrubber, d)
    raw = zip_text(path)
    assert "123-45-6789" not in raw and "234-56-7890" not in raw
    assert len(result.replacements) == 2


# Scenario: text outside paragraphs: field codes, a simple field, a legacy
# form-field default, picture alt text, app.xml, custom.xml, customXml data,
# a glossary part and a hyperlink target.
# Protects: every XML part and text attribute is scrubbed.
# A failure means SSNs hide in parts users never see.
def test_other_parts_and_attributes(tmp_path, scrubber):
    d = docx.Document()
    _paragraph_xml(d, '<w:r><w:instrText>HYPERLINK "https://x/?ssn=567-89-0123"</w:instrText></w:r>'
                      '<w:fldSimple w:instr="MERGEFIELD ssn 678-90-1234"/>'
                      '<w:r><w:fldChar w:fldCharType="begin"><w:ffData><w:textInput>'
                      '<w:default w:val="SSN 789-01-2345"/></w:textInput></w:ffData></w:fldChar></w:r>')
    source = tmp_path / "in.docx"
    d.save(source)
    _add_parts(source, {
        "docProps/app.xml": b'<?xml version="1.0"?><Properties><Company>SSN 111-22-3333</Company></Properties>',
        "docProps/custom.xml": b'<?xml version="1.0"?><Properties><p name="x">acct 000012345</p></Properties>',
        "customXml/item1.xml": b'<?xml version="1.0"?><data><ssn>222-33-4444</ssn></data>',
        "word/glossary/document.xml": (b'<?xml version="1.0"?><w:document xmlns:w="http://schemas.'
                                       b'openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p>'
                                       b'<w:r><w:t>SSN 333-44-5555</w:t></w:r></w:p></w:body></w:document>'),
        "word/_rels/extra.xml.rels": (b'<?xml version="1.0"?><Relationships><Relationship Id="r9" '
                                      b'Target="https://x/?ssn=444-55-6666" TargetMode="External"/>'
                                      b'</Relationships>'),
        "word/charts/chart1.xml": b'<?xml version="1.0"?><c><v>SSN 555-66-7777</v><pic descr="SSN 166-77-8888"/></c>',
    })
    target = tmp_path / "out.docx"
    result = scrub_docx(source, target, scrubber)
    raw = zip_text(target)
    for original in ("567-89-0123", "678-90-1234", "789-01-2345", "111-22-3333", "000012345",
                     "222-33-4444", "333-44-5555", "444-55-6666", "555-66-7777", "166-77-8888"):
        assert original not in raw, original
    locations = {r.location for r in result.replacements}
    assert "glossary body, paragraph 1" in locations
    assert "word/_rels/extra.xml.rels (Target)" in locations


# Scenario: revision IDs and colours that look like numbers.
# Protects: non-text attributes are never changed (that would corrupt the
# file), even when they equal a dictionary number.
# A failure means Word can't open the scrubbed file.
def test_code_attributes_untouched(tmp_path, scrubber):
    d = docx.Document()
    _paragraph_xml(d, '<w:pPr><w:rPr><w:color w:val="000012"/></w:rPr></w:pPr>'
                      '<w:r w:rsidR="00012345"><w:t>hi</w:t></w:r>')
    _, result, path = run(tmp_path, scrubber, d)
    assert result.replacements == [] and 'w:rsidR="00012345"' in zip_text(path)


# Scenario: an embedded workbook (chart data), an embedded OLE object and a
# picture.
# Protects: embedded .xlsx is scrubbed with the Excel handler; what can't be
# read is named in warnings.
# A failure means chart data leaks or unread content goes unmentioned.
def test_embedded_files_and_pictures(tmp_path, scrubber):
    import io
    import openpyxl

    wb = openpyxl.Workbook()
    wb.active.append(["SSN"])
    wb.active.append(["123-45-6789"])
    buffer = io.BytesIO()
    wb.save(buffer)
    d = docx.Document()
    d.add_paragraph("x")
    source = tmp_path / "in.docx"
    d.save(source)
    _add_parts(source, {"word/embeddings/Sheet1.xlsx": buffer.getvalue(),
                        "word/embeddings/oleObject1.bin": b"\x00binary",
                        "word/media/image1.png": b"\x89PNG"})
    target = tmp_path / "out.docx"
    result = scrub_docx(source, target, scrubber)
    with zipfile.ZipFile(target) as archive:
        inner = archive.read("word/embeddings/Sheet1.xlsx")
    inner_path = tmp_path / "inner.xlsx"
    inner_path.write_bytes(inner)
    assert "123-45-6789" not in zip_text(inner_path)
    assert result.replacements[0].location == "embedded Sheet1.xlsx: Sheet!A2"
    assert "embedded object oleObject1.bin was NOT scrubbed" in result.warnings
    assert "1 picture(s) were not checked (text in images needs OCR)" in result.warnings


# Scenario: suspected numbers in a document, in one embedded in it and in a
# workbook embedded in that one, then a number after them.
# Protects: each place names the embedded file it is in, as for replacements.
# A failure means the owner looks for a number in the wrong document.
def test_suspects_in_embedded_files_say_where(tmp_path, scrubber):
    import openpyxl

    wb = openpyxl.Workbook()
    wb.active.append(["Account Number"])
    wb.active.append(["66001122"])
    wb.save(tmp_path / "sheet.xlsx")
    for name, line, part, inner in (
            ("inner.docx", "Account 66001133", "Sheet1.xlsx", "sheet.xlsx"),
            ("outer.docx", "Account 66001144", "doc1.docx", "inner.docx")):
        d = docx.Document()
        d.add_paragraph(line)
        d.save(tmp_path / name)
        _add_parts(tmp_path / name, {f"word/embeddings/{part}": (tmp_path / inner).read_bytes()})
    scrub_docx(tmp_path / "outer.docx", tmp_path / "out.docx", scrubber)
    scrubber.scrub("Account 66001155", "row 1")
    assert {s.original: s.location for s in scrubber.take_suspects()} == {
        "66001144": "body, paragraph 1",
        "66001133": "embedded doc1.docx: body, paragraph 1",
        "66001122": "embedded doc1.docx: embedded Sheet1.xlsx: Sheet!A2",
        "66001155": "row 1"}


# Scenario: the post-save check finds a value still readable.
# Protects: an unsafe output is deleted and the error names only the part.
# A failure means a missed spot ships silently.
def test_verify_deletes_unsafe_output(tmp_path, scrubber, monkeypatch):
    d = docx.Document()
    d.add_paragraph("SSN 078-05-1120")
    source = tmp_path / "in.docx"
    d.save(source)
    # Simulate a bug: the every-node pass stops scrubbing anything.
    monkeypatch.setattr("scrubber.handlers.word_handler._scrub_paragraphs",
                        lambda data, *a: data)
    monkeypatch.setattr("scrubber.handlers.word_handler.scrub_xml_part",
                        lambda data, *a, **k: data)
    with pytest.raises(ValueError) as info:
        scrub_docx(source, tmp_path / "out.docx", scrubber)
    assert "word/document.xml" in str(info.value) and "078" not in str(info.value)
    assert not (tmp_path / "out.docx").exists()


# Scenario: zip files with too many parts or too much total data.
# Protects: zip bombs are refused before anything is unpacked.
# A failure means a crafted file could fill the disk or memory.
def test_zip_limits(tmp_path, scrubber, monkeypatch):
    d = docx.Document()
    d.add_paragraph("x")
    source = tmp_path / "in.docx"
    d.save(source)
    monkeypatch.setattr(office_zip, "MAX_ENTRIES", 3)
    with pytest.raises(ValueError, match="too many parts"):
        scrub_docx(source, tmp_path / "out.docx", scrubber)
    monkeypatch.setattr(office_zip, "MAX_ENTRIES", 10_000)
    monkeypatch.setattr(office_zip, "MAX_TOTAL_BYTES", 100)
    with pytest.raises(ValueError, match="too large"):
        scrub_docx(source, tmp_path / "out.docx", scrubber)


# Scenario: an unrecognised binary part (printer settings) and a font file.
# Protects: unrecognised parts are named in a warning; fonts are not.
# A failure means unedited content is copied without the user knowing.
def test_unrecognised_parts_warn(tmp_path, scrubber):
    d = docx.Document()
    d.add_paragraph("x")
    source = tmp_path / "in.docx"
    d.save(source)
    _add_parts(source, {"word/printerSettings/settings1.bin": b"\x00printer",
                        "word/fonts/font1.odttf": b"\x00"})
    result = scrub_docx(source, tmp_path / "out.docx", scrubber)
    assert result.warnings == ["part word/printerSettings/settings1.bin was copied without being checked"]


# Scenario: an unrecognised binary part that visibly holds an SSN.
# Protects: such a part fails the whole file (fail-closed); the message
# names the part, not the value.
# A failure means the SSN ships inside a part we can't edit.
def test_unrecognised_part_with_ssn_fails(tmp_path, scrubber):
    d = docx.Document()
    d.add_paragraph("x")
    source = tmp_path / "in.docx"
    d.save(source)
    _add_parts(source, {"word/printerSettings/settings1.bin": b"\x00SSN 456-78-9012"})
    with pytest.raises(ValueError, match="settings1.bin holds sensitive text") as info:
        scrub_docx(source, tmp_path / "out.docx", scrubber)
    assert "456" not in str(info.value)


# Scenario: an unrecognised binary part holding a labelled account, a long
# number with no label and nothing else; first unlisted, then in the dictionary.
# Protects: the file is written and the account is listed with the part's
# name, the unlabelled digits are not (binary data is full of them); a
# dictionary account there still fails the file.
# A failure means a file is refused over an unapproved number, an account in
# such a part goes unmentioned, or a listed account ships readable.
def test_unlisted_account_in_unrecognised_part(tmp_path, scrubber, make_settings):
    d = docx.Document()
    d.add_paragraph("x")
    source, target = tmp_path / "in.docx", tmp_path / "out.docx"
    d.save(source)
    _add_parts(source, {"word/printerSettings/settings1.bin": b"Account 87654321 \x00 99887766 \x00"})
    result = scrub_docx(source, target, scrubber)
    assert result.replacements == [] and target.exists()
    assert [(s.original, s.reason, s.location) for s in scrubber.take_suspects()] == [
        ("87654321", "label", "part word/printerSettings/settings1.bin")]
    path = write_dictionary(tmp_path / "listed.xlsx", [("87654321", "ACCT1")])
    listed = TextScrubber(make_settings(dictionary=path), AccountDictionary.load(path))
    with pytest.raises(ValueError, match="holds sensitive text"):
        scrub_docx(source, tmp_path / "out2.docx", listed)


# Scenario: embedded HTML/RTF chunks (altChunk) in plain, base64,
# quoted-printable and UTF-16 form, found by extension or by relationship.
# Protects: every text chunk fails the file, whatever its encoding, since
# Word shows it as body text and we can't search or edit it reliably.
# A failure means an encoded SSN is published inside the "scrubbed" file.
@pytest.mark.parametrize("name, data, rels", [
    ("word/afchunk.mht", b"SSN 456-78-9012", None),
    ("word/afchunk.mht", b"Content-Transfer-Encoding: base64\n\nU1NOIDQ1Ni03OC05MDEy", None),
    ("word/afchunk.mht", b"Content-Transfer-Encoding: quoted-printable\n\nSSN 456-78-=\n9012", None),
    ("word/afchunk.htm", "SSN 456-78-9012".encode("utf-16"), None),
    ("word/chunk.dat", b"{\\rtf1 SSN 456-78-9012}", "chunk.dat"),
])
def test_text_chunks_fail_closed(tmp_path, scrubber, name, data, rels):
    d = docx.Document()
    d.add_paragraph("x")
    source = tmp_path / "in.docx"
    d.save(source)
    parts = {name: data}
    if rels:
        with zipfile.ZipFile(source) as archive:
            doc_rels = archive.read("word/_rels/document.xml.rels").decode()
        parts["word/_rels/document.xml.rels"] = doc_rels.replace(
            "</Relationships>",
            '<Relationship Id="rIdChunk" Type="http://schemas.openxmlformats.org/officeDocument/'
            f'2006/relationships/aFChunk" Target="{rels}"/></Relationships>').encode()
    _add_parts(source, parts)
    with pytest.raises(ValueError, match="embedded HTML/RTF chunk .* can't be scrubbed safely"):
        scrub_docx(source, tmp_path / "out.docx", scrubber)


# Scenario: a field code split over two runs, as Word does after editing.
# Protects: field-code pieces are joined before scrubbing.
# A failure means SSNs in hyperlink/merge fields survive when split.
def test_split_field_code(tmp_path, scrubber):
    d = docx.Document()
    _paragraph_xml(d, '<w:r><w:instrText>HYPERLINK "https://x/?ssn=123-45-</w:instrText></w:r>'
                      '<w:r><w:instrText>6789"</w:instrText></w:r>')
    _, result, path = run(tmp_path, scrubber, d)
    raw = zip_text(path)
    assert "123-45-" not in raw and len(result.replacements) == 1


# Scenario: document variables, legacy drop-down entries, VML alt text,
# WordArt text, a bookmark anchor, and mixed content in customXml.
# Protects: every text-bearing attribute and tail text is scrubbed.
# A failure means SSNs hide in attributes or after child elements.
def test_more_text_attributes_and_tails(tmp_path, scrubber):
    d = docx.Document()
    _paragraph_xml(d, '<w:hyperlink w:anchor="ssn 234-56-7891"><w:r><w:t>x</w:t></w:r></w:hyperlink>'
                      '<w:r><w:fldChar w:fldCharType="begin"><w:ffData><w:ddList>'
                      '<w:listEntry w:val="SSN 345-67-8912"/></w:ddList></w:ffData></w:fldChar></w:r>')
    source = tmp_path / "in.docx"
    d.save(source)
    _add_parts(source, {
        "word/settings.xml": (b'<?xml version="1.0"?><w:settings xmlns:w="http://schemas.openxml'
                              b'formats.org/wordprocessingml/2006/main"><w:docVars><w:docVar '
                              b'w:name="client" w:val="SSN 234-56-7890"/></w:docVars></w:settings>'),
        "word/vml1.vml": b'<xml><shape alt="SSN 456-78-9013"><textpath string="SSN 567-89-0124"/></shape></xml>',
        "customXml/item9.xml": b'<?xml version="1.0"?><n>SSN <b>x</b> 567-89-0123</n>',
    })
    target = tmp_path / "out.docx"
    scrub_docx(source, target, scrubber)
    raw = zip_text(target)
    for original in ("234-56-7891", "345-67-8912", "234-56-7890", "456-78-9013",
                     "567-89-0124", "567-89-0123"):
        assert original not in raw, original


# Scenario: a .docx embedded in a .docx embedded in ... deeper than allowed.
# Protects: nesting is limited, and refused rather than copied unscrubbed.
# A failure means a crafted file can multiply work without bound.
def test_embedding_depth_limit(tmp_path, scrubber, monkeypatch):
    from scrubber.handlers import word_handler

    d = docx.Document()
    d.add_paragraph("inner")
    inner = tmp_path / "inner.docx"
    d.save(inner)
    outer = tmp_path / "in.docx"
    docx.Document().save(outer)
    _add_parts(outer, {"word/embeddings/doc1.docx": inner.read_bytes()})
    monkeypatch.setattr(word_handler, "MAX_EMBED_DEPTH", 0)
    with pytest.raises(ValueError, match="nested too deeply"):
        scrub_docx(outer, tmp_path / "out.docx", scrubber)
    monkeypatch.setattr(word_handler, "MAX_EMBED_DEPTH", 3)
    result = scrub_docx(outer, tmp_path / "out.docx", scrubber)
    assert not list(tmp_path.glob(".embedded-*"))  # work files cleaned up
    assert result is not None


# Scenario: embedded objects Word can hold that we can't edit: a CSV, and a
# binary object storing text as UTF-16.
# Protects: they fail the file when they visibly hold an SSN.
# A failure means an embedded SSN ships unchanged behind only a warning.
@pytest.mark.parametrize("name, data", [
    ("word/embeddings/data.csv", b"name,ssn\nA,123-45-6789\n"),
    ("word/embeddings/oleObject1.bin", b"\xd0\xcf" + "SSN 123-45-6789".encode("utf-16-le")),
    ("word/embeddings/oleObject2.bin", b"\xd0\xcf\x00" + "SSN 123-45-6789".encode("utf-16-le")),
])
def test_embedded_objects_with_ssn_fail(tmp_path, scrubber, name, data):
    d = docx.Document()
    d.add_paragraph("x")
    source = tmp_path / "in.docx"
    d.save(source)
    _add_parts(source, {name: data})
    with pytest.raises(ValueError, match="holds sensitive text"):
        scrub_docx(source, tmp_path / "out.docx", scrubber)


# Scenario: the body saved under an unusual part name (word/document2.xml),
# with an account number split across two runs.
# Protects: paragraph text in any Word part is scrubbed, joined across runs.
# A failure means text in oddly named parts is skipped by both passes.
def test_unusual_part_name_is_scrubbed(tmp_path, scrubber):
    d = docx.Document()
    d.add_paragraph("x")
    source = tmp_path / "in.docx"
    d.save(source)
    with zipfile.ZipFile(source) as archive:
        body = archive.read("word/document.xml").decode()
    body = body.replace("<w:t>x</w:t>", "<w:t>Account 9876</w:t></w:r><w:r><w:t>5432</w:t>")
    _add_parts(source, {"word/document2.xml": body.encode()})
    target = tmp_path / "out.docx"
    scrub_docx(source, target, scrubber)
    assert approve(scrubber) == ["98765432"]
    result = scrub_docx(source, target, scrubber)
    assert "98765432" not in zip_text(target).replace("</w:t></w:r><w:r><w:t>", "")
    assert any(r.location.startswith("word/document2.xml") for r in result.replacements)


# Scenario: a table whose first row is one merged cell holding a title that
# mentions accounts, with the real header in the second row.
# Protects: the title is not taken for a header; the row below it is, so
# accounts, with letters too, are listed (and replaced once approved) and
# order numbers are not.
# A failure means accounts are missed or order numbers are replaced.
def test_header_below_titles(tmp_path, scrubber):
    d = docx.Document()
    table = d.add_table(rows=1, cols=3)
    for values in (["Order No", "Account Number", "Amount"], ["33000001", "9988001122", "10.50"],
                   ["33000002", "CD1122334", "11.50"], ["33000003", "000012345", "12.50"]):
        for cell, value in zip(table.add_row().cells, values):
            cell.text = value
    table.cell(0, 0).merge(table.cell(0, 2)).text = "Account Activity Report"
    out, result, _ = run_approved(tmp_path, scrubber, d)
    rows = [[cell.text for cell in row.cells] for row in out.tables[0].rows]
    assert rows[0][0] == "Account Activity Report"
    assert rows[1:] == [["Order No", "Account Number", "Amount"], ["33000001", "ACCT4", "10.50"],
                        ["33000002", "ACCT5", "11.50"], ["33000003", "ACCT1", "12.50"]]
    assert result.replacements[0].location == "body, table 1, row 3, cell 2"
