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
from scrubber.handlers import word_handler
from scrubber.handlers.word_handler import _apply, scrub_docx
from scrubber.scrub import TextScrubber
from tests.conftest import zip_text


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
    assert para.text == "Account ACC001 is closed."
    assert para.runs[1].bold and para.runs[1].text == "ACC001"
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
    assert out.paragraphs[0].text == "SSN XXX-XX-XXXX and acct ACC002 end"


# Scenario: a table with an "Account Number" header column.
# Protects: header hints, table locations, and untouched other cells.
# A failure means account columns in Word tables survive.
def test_table_header_hint(tmp_path, scrubber):
    d = docx.Document()
    table = d.add_table(rows=3, cols=2)
    table.cell(0, 0).text, table.cell(0, 1).text = "Name", "Account Number"
    table.cell(1, 0).text, table.cell(1, 1).text = "Ann", "87654321"
    table.cell(2, 0).text, table.cell(2, 1).text = "87654321", "12345"
    out, result, _ = run(tmp_path, scrubber, d)
    t = out.tables[0]
    assert t.cell(1, 1).text == "ACC004"
    assert t.cell(2, 1).text == "ACC001"
    # Same number in the Name column is now known, so it is replaced too.
    assert t.cell(2, 0).text == "ACC004"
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
    assert out.sections[0].footer.paragraphs[0].text == "acct ACC001"
    assert out.core_properties.title == "Statement for acct ACC002"
    raw = zip_text(path)
    for original in ("078-05-1120", "000012345", "123-45-6789", "000023456"):
        assert original not in raw
    locations = {r.location for r in result.replacements}
    assert {"header1, paragraph 1", "footer1, paragraph 1", "comments, paragraph 1",
            "document properties (title)"} <= locations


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
    assert "Outer acct ACC001" in raw and "Inner SSN XXX-XX-XXXX" in raw
    assert len(result.replacements) == 2


# Scenario: a document with nothing sensitive.
# Protects: untouched parts are copied byte-for-byte.
# A failure means needless rewrites that could alter the document.
def test_clean_document_parts_identical(tmp_path, scrubber):
    d = docx.Document()
    d.add_paragraph("Nothing to see. Call 555-123-4567.")
    _, result, path = run(tmp_path, scrubber, d)
    assert result.replacements == []
    with zipfile.ZipFile(tmp_path / "in.docx") as a, zipfile.ZipFile(path) as b:
        assert a.namelist() == b.namelist()
        assert all(a.read(n) == b.read(n) for n in a.namelist())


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
    monkeypatch.setattr(word_handler, "MAX_PART_BYTES", 10)
    with pytest.raises(ValueError, match="too large"):
        run(tmp_path, scrubber, d)


# Scenario: _apply with a replacement spanning three pieces and an empty one.
# Protects: the splice logic in isolation.
# A failure means text is lost or duplicated around replacements.
def test_apply_spans_pieces():
    class Piece:
        def __init__(self, text):
            self.text, self.attrs = text, {}

        def set(self, key, value):
            self.attrs[key] = value

    pieces = [Piece("ab12"), Piece(""), Piece("34"), Piece("56cd")]
    _apply(pieces, [(2, 8, "X", None)])
    assert [p.text for p in pieces] == ["abX", "", "", "cd"]
