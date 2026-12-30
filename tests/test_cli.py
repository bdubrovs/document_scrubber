"""
WHAT IS UNDER TEST
    scrubber/cli.py end to end: settings + dictionary + every handler +
    report, through main() exactly as `python -m scrubber` runs it.

HOW IT WORKS
    The `workspace` fixture builds, in tmp_path:
        settings.ini      pointing at accounts.xlsx and out/
        accounts.xlsx     the user's sample dictionary (3 rows); the files
                          also hold the unlisted account 87654321, so a run
                          over them ends with exit code 3
        in/               one file of every supported type, a sub-folder,
                          an unsupported .txt, a hidden file and an Excel
                          lock file
    Every test records SHA-256 hashes of all input files and the dictionary
    first and can check them after, proving a run never modifies them. Output is captured
    with pytest's capsys.
"""

from __future__ import annotations

import hashlib
import subprocess
import sys
import zipfile
from dataclasses import replace
from pathlib import Path

import docx
import openpyxl
import pymupdf
import pytest

from scrubber import cli
from scrubber import run as run_module
from scrubber.dictionary import AccountDictionary, DictionaryError
from scrubber.handlers import pdf_handler
from scrubber.settings import load_settings
from tests.conftest import SAMPLE_ROWS, approve_found, read_dictionary, write_dictionary, zip_text

ORIGINALS = ["078-05-1120", "000012345", "87654321", "123-45-6789", "000023456"]


class Workspace:
    def __init__(self, root: Path):
        self.root = root
        self.inputs = root / "in"
        self.out = root / "out"
        self.dictionary = write_dictionary(root / "accounts.xlsx", SAMPLE_ROWS)
        self.settings = root / "settings.ini"
        self.settings.write_text(
            "[paths]\ndictionary = accounts.xlsx\noutput_folder = out\n", encoding="utf-8")
        self._build_inputs()
        self.hashes = self._hash_inputs()

    def _build_inputs(self):
        sub = self.inputs / "sub"
        sub.mkdir(parents=True)
        (self.inputs / "clients.csv").write_text(
            "Name,Account Number,SSN\nAnn,000012345,078-05-1120\nBob,87654321,123456789\n")
        wb = openpyxl.Workbook()
        wb.active.append(["Acct", "Notes"])
        wb.active.append([87654321, "SSN 123-45-6789"])
        wb.save(sub / "book.xlsx")
        d = docx.Document()
        d.add_paragraph("Account 000023456 belongs to SSN 078-05-1120.")
        d.save(self.inputs / "letter.docx")
        pdf = pymupdf.open()
        pdf.new_page().insert_text((72, 72), "acct 87654321 / SSN 123-45-6789")
        pdf.save(self.inputs / "report.pdf")
        (self.inputs / "readme.txt").write_text("SSN 078-05-1120")
        (self.inputs / ".hidden.csv").write_text("SSN 078-05-1120")
        (self.inputs / "~$letter.docx").write_text("lock")

    def _hash_inputs(self):
        files = [p for p in sorted(self.inputs.rglob("*")) if p.is_file()] + [self.dictionary]
        return {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in files}

    def approve(self, *inputs):
        """Add the accounts found in the inputs to the dictionary, as the owner would."""
        added = approve_found(inputs or [self.inputs], load_settings(self.settings))
        self.hashes = self._hash_inputs()
        return added

    def assert_inputs_unchanged(self):
        """The originals and the dictionary are what they were before the run."""
        for path, digest in self.hashes.items():
            assert hashlib.sha256(path.read_bytes()).hexdigest() == digest, f"{path} changed"

    def run(self, *extra, inputs=None):
        args = [str(p) for p in (inputs or [self.inputs])] + ["--settings", str(self.settings), *extra]
        return cli.main(args)


@pytest.fixture
def ws(tmp_path):
    return Workspace(tmp_path)


def output_text(path: Path) -> str:
    """All readable text of an output file, whatever its type."""
    if path.suffix == ".pdf":
        doc = pymupdf.open(path)
        text = "\n".join(p.get_text() for p in doc)
        doc.close()
        return text
    if path.suffix in (".docx", ".xlsx"):
        return zip_text(path)
    return path.read_text()


# Scenario: a full run over a mixed folder.
# Protects: every supported file is scrubbed into the same relative path;
# unsupported/hidden/lock files are not; an approved account gets its one ID
# in every file; originals and dictionary untouched; the report lists changes
# with masked originals only.
# A failure means the tool as a whole doesn't do its job.
def test_full_run(ws, capsys):
    assert ws.approve() == ["87654321"]
    assert ws.run() == 0
    out = capsys.readouterr().out
    produced = sorted(p.relative_to(ws.out).as_posix() for p in ws.out.rglob("*") if p.is_file())
    assert produced == ["clients.csv", "letter.docx", "report.pdf", "sub/book.xlsx"]

    for path in ws.out.rglob("*.*"):
        text = output_text(path)
        for original in ORIGINALS:
            assert original not in text, f"{original} left in {path.name}"

    assert "Ann,ACCT1,XXX-XX-XXXX\nBob,ACCT4,XXX-XX-XXXX" in (ws.out / "clients.csv").read_text()
    assert "ACCT4" in output_text(ws.out / "report.pdf")
    assert "ACCT2" in output_text(ws.out / "letter.docx")
    assert read_dictionary(ws.dictionary) == SAMPLE_ROWS + [("87654321", "ACCT4")]
    ws.assert_inputs_unchanged()

    assert "readme.txt   SKIPPED: unsupported file type" in out
    assert "row 2, column B (Account Number)  account  ******345   -> ACCT1" in out
    assert "Summary: 4 scrubbed, 1 skipped | " in out
    assert f"(dictionary: {ws.dictionary})" in out
    for original in ORIGINALS:
        assert original not in out
    assert not list(ws.out.glob(".scrubbing-*"))  # staging cleaned up


# Scenario: running the tool again on its own output, every account listed.
# Protects: scrubbed files contain nothing left to scrub.
# A failure means outputs still hold findable values.
def test_rerun_on_output_finds_nothing(ws, capsys):
    ws.approve()
    ws.run()
    capsys.readouterr()
    again = ws.root / "again"
    assert ws.run("--out", str(again), inputs=[ws.out]) == 0
    assert "| 0 SSNs, 0 account numbers" in capsys.readouterr().out


# Scenario: one corrupt file among good ones.
# Protects: a bad file is reported FAILED (exit 1) in plain words, and the
# others are still scrubbed and published.
# A failure means one bad file blocks the whole batch, or fails silently.
def test_one_bad_file(ws, capsys):
    (ws.inputs / "broken.docx").write_text("not a zip")
    assert ws.run() == 1
    out = capsys.readouterr().out
    assert "broken.docx   FAILED: not a valid Word file." in out
    assert "BadZipFile" not in out
    assert (ws.out / "clients.csv").exists() and not (ws.out / "broken.docx").exists()


# Scenario: files that aren't really Word or Excel: plain text, an empty file,
# and the first bytes of an old or password-protected Office file. One has a
# capitalised extension.
# Protects: the message names the right program, the likely causes and what to
# do, and nothing is written for the file.
# A failure means the user gets a technical error, or advice for the wrong program.
@pytest.mark.parametrize("name, program, old, new", [
    ("a.docx", "Word", ".doc", ".docx"),
    ("a.xlsx", "Excel", ".xls", ".xlsx"),
    ("A.XLSX", "Excel", ".xls", ".xlsx"),
])
@pytest.mark.parametrize("content", [b"plain text", b"", bytes.fromhex("d0cf11e0a1b11ae1") + bytes(600)])
def test_not_an_office_file(ws, capsys, name, program, old, new, content):
    source = ws.root / name
    source.write_bytes(content)
    assert ws.run(inputs=[source]) == 1
    out = capsys.readouterr().out
    assert f"FAILED: not a valid {program} file." in out
    assert "password-protected" in out and f"(such as {old}) renamed to {new}." in out
    assert f"Open it in {program}, save it as a new {new} file" in out
    assert "zip" not in out.lower() and not (ws.out / name).exists()


def cut_pdf(pages, keep, xmp=False):
    """The start of a made-up PDF, like a download that stopped early.

    pages  how many pages the whole PDF has
    keep   how much to keep: a number of bytes, or a share such as 0.25
    xmp    True to give it XMP metadata, as most programs do
    """
    document = pymupdf.open()
    for number in range(pages):
        page = document.new_page()
        for line in range(20):
            page.insert_text((50, 60 + line * 20), f"Made-up page {number + 1} line {line + 1}")
    if xmp:
        document.set_xml_metadata("<x>made-up</x>")
    content = document.tobytes()
    return content[:keep if isinstance(keep, int) else int(len(content) * keep)]


# Scenario: PDFs that can't be read: one with a password, an empty one, one
# cut off after its first line, one that is plain text, and three cut off early
# that PyMuPDF does open: with no pages left, with some pages gone, and with
# the metadata gone.
# Protects: the message says in plain words what is wrong and what to do, with
# no technical error or folder name in it, and nothing is written for the file.
# A failure means the user gets a technical error and no way forward.
@pytest.mark.parametrize("content, reason, advice", [
    (None, "this PDF is password-protected.", "save a copy without one"),
    (b"", "not a valid PDF file.", "Download or export it again"),
    (b"%PDF-1.7\n", "not a valid PDF file.", "Download or export it again"),
    (b"plain text", "not a valid PDF file.", "Download or export it again"),
    (cut_pdf(1, 60), "not a valid PDF file.", "Download or export it again"),
    (cut_pdf(5, 0.25), "not a valid PDF file.", "Download or export it again"),
    (cut_pdf(1, 0.5, xmp=True), "not a valid PDF file.", "Download or export it again"),
], ids=["password", "empty", "first line", "plain text", "no pages", "lost pages", "lost metadata"])
def test_unreadable_pdf(ws, capsys, content, reason, advice):
    source = ws.root / "a.pdf"
    if content is None:
        document = pymupdf.open()
        document.new_page()
        document.save(source, encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="pw", owner_pw="pw")
    else:
        source.write_bytes(content)
    assert ws.run(inputs=[source]) == 1
    out = capsys.readouterr().out
    failed = next(line for line in out.splitlines() if "FAILED" in line)
    assert f"FAILED: {reason}" in failed and advice in failed
    assert "Error" not in failed and str(ws.root) not in failed
    assert not (ws.out / "a.pdf").exists()


# Scenario: a five-page PDF that lost only its last part, where every page is
# still there.
# Protects: it is repaired and scrubbed as before, with the text of all pages.
# A failure means a file that can still be used is refused, or loses text.
def test_slightly_cut_off_pdf(ws):
    source = ws.root / "a.pdf"
    source.write_bytes(cut_pdf(5, 0.9))
    assert ws.run(inputs=[source]) == 0
    with pymupdf.open(ws.out / "a.pdf") as document:
        assert [f"Made-up page {number} line 20" in page.get_text()
                for number, page in enumerate(document, 1)] == [True] * 5


# Scenario: saving a sound PDF fails for a reason of its own.
# Protects: that error is passed on as it is.
# A failure means the user is told to download a good file again, and the real
# problem stays hidden.
@pytest.mark.parametrize("error", [ValueError, pymupdf.mupdf.FzErrorArgument])
def test_other_save_failures_keep_their_message(tmp_path, monkeypatch, error):
    document = pymupdf.open()
    document.new_page()

    def refused(*args, **kwargs):
        """document.save(), failing for another reason."""
        raise error("something else")

    monkeypatch.setattr(document, "save", refused)
    with pytest.raises(error, match="something else") as caught:
        pdf_handler._save(document, tmp_path / "a.pdf")
    assert not isinstance(caught.value, pdf_handler.UnreadablePdf)


# Scenario: a good PDF the user has no permission to read. PyMuPDF reports it
# with the same error as a damaged one.
# Protects: the message blames the permission, not the file, and shows no path.
# A failure means the user downloads a good file again, which doesn't help.
def test_pdf_without_permission(ws, monkeypatch):
    source = ws.root / "a.pdf"
    document = pymupdf.open()
    document.new_page()
    document.save(source)

    def damaged(*args):
        """pymupdf.open(), for a file it may not read."""
        raise pymupdf.FileDataError(f"Failed to open file '{source}'.")

    def refused(*args):
        """open(), for a file the user may not read."""
        raise PermissionError(13, "Permission denied", str(source))

    monkeypatch.setattr(pdf_handler.pymupdf, "open", damaged)
    monkeypatch.setattr(pdf_handler, "open", refused, raising=False)
    with pytest.raises(pdf_handler.UnreadablePdf) as caught:
        pdf_handler._open_pdf(source)
    message = str(caught.value)
    assert "can't be read (Permission denied)" in message and "damaged" not in message
    assert str(ws.root) not in message


# Scenario: a real Word file with one part's bytes damaged, so it still opens
# as a zip but that part can't be unpacked.
# Protects: the message says part of the file is damaged, not that it isn't a
# Word file, and no copy is written.
# A failure means the user is sent looking for the wrong problem.
def test_damaged_part_of_an_office_file(ws, capsys):
    source = ws.root / "damaged.docx"
    with zipfile.ZipFile(source, "w") as archive:  # stored, so the text can be found below
        archive.writestr("word/document.xml", "<w>hello</w>")
    source.write_bytes(source.read_bytes().replace(b"hello", b"jello"))
    assert ws.run(inputs=[source]) == 1
    out = capsys.readouterr().out
    assert "FAILED: part of this Word file, or a file embedded in it, is damaged." in out
    assert "BadZipFile" not in out and not (ws.out / "damaged.docx").exists()


# Scenario: a sound Word file holding an embedded workbook that isn't one.
# Protects: the message points at the embedded file too, and says to remove or
# replace it, since saving again in Word wouldn't repair it.
# A failure means the user follows the advice and the file still fails.
def test_damaged_file_embedded_in_a_word_file(ws, capsys):
    source = ws.root / "outer.docx"
    docx.Document().save(source)
    with zipfile.ZipFile(source, "a") as archive:
        archive.writestr("word/embeddings/book.xlsx", b"not a workbook")
    assert ws.run(inputs=[source]) == 1
    out = capsys.readouterr().out
    assert "a file embedded in it, is damaged." in out
    assert "remove or replace anything that won't open" in out
    assert not (ws.out / "outer.docx").exists()


# Scenario: --show-originals, --report and --quiet.
# Protects: options change only what they should.
# A failure means options are ignored or leak numbers.
def test_options(ws, capsys):
    report = ws.root / "report.csv"
    assert ws.run("--show-originals", "--report", str(report)) == 3
    out = capsys.readouterr().out
    assert "WARNING: full original numbers" in out and "078-05-1120" in out
    assert "078-05-1120" in report.read_text()
    assert ws.run("--quiet", "--out", str(ws.root / "q")) == 3
    out = capsys.readouterr().out
    assert out.startswith("Summary:") and "ACCT1" not in out


# Scenario: settings.ini says show_originals = yes, but --no-show-originals
# is given.
# Protects: originals can be hidden for one run whatever the file says.
# A failure means there's no way to mask a single run.
def test_no_show_originals_overrides_settings(ws, capsys):
    ws.settings.write_text(ws.settings.read_text() + "[report]\nshow_originals = yes\n")
    assert ws.run("--no-show-originals") == 3
    assert "078-05-1120" not in capsys.readouterr().out


# Scenario: last3 mode.
# Protects: accounts in the dictionary keep their last 3 digits, any other is
# left and listed, and the dictionary is untouched.
# A failure means last3 mode edits the dictionary, leaks a listed account, or
# masks a number nobody approved.
def test_last3_mode(ws, capsys):
    assert ws.run("--mode", "last3") == 3
    assert "Ann,******345,XXX-XX-XXXX\nBob,87654321,XXX" in (ws.out / "clients.csv").read_text()
    out = capsys.readouterr().out
    assert f"(dictionary: {ws.dictionary}, last 3 digits)" in out
    assert "*****321" in out and "87654321" not in out
    ws.assert_inputs_unchanged()


# Scenario: one account written with different leading zeros across files
# and formats: the dictionary holds 000012345 (written 12345 in a number
# column and 0000012345 in a note), and an approved account is labelled
# 0087654321 in a CSV but appears bare as 87654321 in a workbook.
# Protects: every form gets the same ID; only one dictionary row is added,
# keeping the zeros as first written.
# A failure means one account gets two IDs, or a form is left readable.
def test_leading_zero_forms_are_one_account(ws, capsys):
    folder = ws.root / "zeros"
    folder.mkdir()
    (folder / "a.csv").write_text(
        "Name,Account Number,Notes\nAnn,12345,see 0000012345\nBob,0087654321,ok\n")
    wb = openpyxl.Workbook()
    wb.active.append(["Notes"])
    wb.active.append(["ref 87654321"])
    wb.active.append([87654321])
    wb.save(folder / "b.xlsx")
    assert ws.approve(folder) == ["0087654321"]
    assert ws.run("--out", str(ws.root / "zout"), inputs=[folder]) == 0
    assert (ws.root / "zout" / "a.csv").read_text() == (
        "Name,Account Number,Notes\nAnn,ACCT1,see ACCT1\nBob,ACCT4,ok\n")
    book = openpyxl.load_workbook(ws.root / "zout" / "b.xlsx").active
    assert [c.value for c in book["A"]] == ["Notes", "ref ACCT4", "ACCT4"]
    assert read_dictionary(ws.dictionary) == SAMPLE_ROWS + [("0087654321", "ACCT4")]


# Scenario: last3 mode with a labelled zero-padded account that isn't in the
# dictionary, and a bare copy without the zeros in another paragraph.
# Protects: the file is written with both left as they are, and one entry
# covers both forms.
# A failure means a file is refused over an account nobody approved, or one
# account is listed as two.
def test_last3_lists_copy_with_other_zeros(ws, capsys):
    folder = ws.root / "zeros3"
    folder.mkdir()
    doc = docx.Document()
    doc.add_paragraph("Reference 87654321 enclosed.")
    doc.add_paragraph("Account 0087654321")
    doc.save(folder / "c.docx")
    settings = replace(load_settings(ws.settings), mode="last3", output_folder=ws.root / "zout3")
    result = run_module.run_scrub([folder], settings)
    assert result.exit_code == 3
    assert [p.text for p in docx.Document(ws.root / "zout3" / "c.docx").paragraphs] == [
        "Reference 87654321 enclosed.", "Account 0087654321"]
    assert [(s.number, s.reason, len(s.places)) for s in result.suspects] == [("0087654321", "label", 2)]


# Scenario: problems that must stop the run before anything happens.
# Protects: bad settings, missing inputs, bad dictionary, open dictionary,
# and unsafe output locations exit 2 with nothing written.
# A failure means a misconfigured run half-completes.
@pytest.mark.parametrize("setup, args, message", [
    (lambda ws: ws.settings.write_text("[accounts]\nmode = nope\n"), [], "[accounts] mode must be"),
    (lambda ws: None, ["--dictionary", "missing.xlsx"], "dictionary not found"),
    (lambda ws: (ws.root / "~$accounts.xlsx").write_text(""), [], "open in Excel"),
    (lambda ws: None, ["--out", "{inputs}"], "output folder can't be the folder being scrubbed"),
])
def test_refuses_to_start(ws, capsys, setup, args, message):
    setup(ws)
    args = [a.replace("{inputs}", str(ws.inputs)) for a in args]
    assert ws.run(*args) == 2
    assert message in capsys.readouterr().err
    assert not ws.out.exists() or not any(ws.out.iterdir())
    ws.assert_inputs_unchanged()


# Scenario: an input path that doesn't exist.
# Protects: a clear error and exit 2 before anything is done.
# A failure means typos in paths go unnoticed or crash.
def test_missing_input(ws, capsys):
    assert ws.run(inputs=[ws.root / "nope"]) == 2
    assert "not found" in capsys.readouterr().err


# Scenario: two input files with the same name given directly.
# Protects: the second output gets " (2)" instead of replacing the first.
# A failure means one scrubbed file is lost without warning.
def test_duplicate_output_names(ws, capsys):
    other = ws.root / "other"
    other.mkdir()
    (other / "clients.csv").write_text("x\n")
    assert ws.run(inputs=[ws.inputs / "clients.csv", other / "clients.csv"]) == 3
    assert (ws.out / "clients.csv").exists()
    assert (ws.out / "clients (2).csv").read_text() == "x\n"


# Scenario: the output folder is the folder an input file is in.
# Protects: the scrubbed copy can never replace its own original.
# A failure means an original is destroyed.
def test_output_would_overwrite_original(ws, capsys):
    assert ws.run("--out", str(ws.inputs), inputs=[ws.inputs / "clients.csv"]) == 2
    assert "would overwrite an input file" in capsys.readouterr().err
    ws.assert_inputs_unchanged()


# Scenario: the output folder holds the dictionary, and an input has the
# same file name as the dictionary.
# Protects: a scrubbed file can never replace the dictionary.
# A failure means every dictionary row is lost after a "successful" run.
def test_output_would_overwrite_dictionary(ws, capsys):
    other = ws.root / "in2"
    other.mkdir()
    (other / "accounts.xlsx").write_bytes(ws.dictionary.read_bytes())
    assert ws.run("--out", str(ws.root), inputs=[other]) == 2
    assert "would overwrite an input file, the dictionary" in capsys.readouterr().err
    assert read_dictionary(ws.dictionary) == SAMPLE_ROWS


# Scenario: --report pointed at an input file, the dictionary, the settings
# file, or one of the outputs.
# Protects: the report can never replace a file we must not change.
# A failure means an original or the dictionary is overwritten by a report.
@pytest.mark.parametrize("target", ["in/clients.csv", "accounts.xlsx", "settings.ini",
                                    "out/clients.csv", "accounts.backup-x.xlsx"])
def test_report_cannot_overwrite_protected_files(ws, capsys, target):
    assert ws.run("--report", str(ws.root / target)) == 2
    assert "--report would overwrite" in capsys.readouterr().err
    ws.assert_inputs_unchanged()


# Scenario: a file and a folder whose names contain an SSN and an account.
# Protects: names are scrubbed in the output and never shown in the report,
# even in the report CSV; the rename is listed as a change.
# A failure means sensitive values leak through file names.
def test_sensitive_file_and_folder_names(ws, capsys):
    folder = ws.inputs / "Acct 87654321"
    folder.mkdir()
    (folder / "Bob 234-56-7890.csv").write_text("x\n")
    report = ws.root / "r.csv"
    ws.approve()
    assert ws.run("--report", str(report)) == 0
    out = capsys.readouterr().out
    assert (ws.out / "Acct ACCT4" / "Bob XXX-XX-XXXX.csv").exists()
    for original in ("234-56-7890", "87654321"):
        assert original not in out and original not in report.read_text()
    assert "folder name" in out and "file name" in out
    assert not [p for p in ws.out.rglob("*") if "234-56-7890" in str(p)]


# Scenario: runs with an account that isn't in the dictionary, in both modes,
# alone and with a broken file, while adding to or saving the dictionary
# is made to fail.
# Protects: a run only reads the dictionary: same bytes, no backup, no lock
# file, nothing else new in its folder.
# A failure means a wrong guess gets into the dictionary and is replaced in
# every later file.
@pytest.mark.parametrize("mode", ["dictionary", "last3"])
@pytest.mark.parametrize("broken", [False, True])
def test_run_never_writes_dictionary(ws, monkeypatch, mode, broken):
    def forbidden(self, *args, **kwargs):
        raise DictionaryError("a run tried to change the dictionary")

    monkeypatch.setattr(AccountDictionary, "save", forbidden)
    monkeypatch.setattr(AccountDictionary, "id_for", forbidden)
    if broken:
        (ws.inputs / "broken.docx").write_text("not a zip")
    before = {p.name for p in ws.root.iterdir()}
    assert ws.run("--mode", mode) == (1 if broken else 3)
    ws.assert_inputs_unchanged()
    assert {p.name for p in ws.root.iterdir()} - before == {"out", "accounts.suspected.xlsx"}


# Scenario: the run is interrupted part-way (Ctrl+C).
# Protects: staging is removed, nothing is published, dictionary untouched;
# the person sees a short message and exit code 130, not a traceback.
# A failure means an interrupted run leaves half-scrubbed output or a
# changed dictionary.
def test_interrupt_leaves_no_trace(ws, monkeypatch, capsys):
    calls = []
    real = run_module._scrub_one

    def interrupt_second(*args):
        calls.append(1)
        if len(calls) == 2:
            raise KeyboardInterrupt
        return real(*args)

    monkeypatch.setattr(run_module, "_scrub_one", interrupt_second)
    assert ws.run() == cli.EXIT_INTERRUPTED
    assert "Stopped (Ctrl+C)" in capsys.readouterr().err
    assert not [p for p in ws.out.rglob("*")]
    ws.assert_inputs_unchanged()


# Scenario: the output folder sits inside the folder being scrubbed.
# Protects: earlier outputs are never re-scrubbed as inputs.
# A failure means each run doubles the files and re-processes outputs.
def test_output_inside_input_is_skipped(ws, capsys):
    nested = ws.inputs / "scrubbed"
    assert ws.run("--out", str(nested)) == 3
    capsys.readouterr()
    assert ws.run("--out", str(nested)) == 3
    assert "Scrubbing 5 files" in capsys.readouterr().out


# Scenario: the dictionary and its backups live inside the input folder.
# Protects: they are never scrubbed (or copied to output).
# A failure means the dictionary itself gets scrubbed and published.
def test_dictionary_inside_input_is_excluded(ws, capsys):
    inner = write_dictionary(ws.inputs / "accounts.xlsx", SAMPLE_ROWS)
    (ws.inputs / "accounts.backup-20240101-000000.xlsx").write_bytes(inner.read_bytes())
    assert ws.run("--dictionary", str(inner)) == 3
    assert not (ws.out / "accounts.xlsx").exists()
    assert not list(ws.out.glob("accounts.backup-*"))


# Scenario: no supported files at all (empty folder).
# Protects: a friendly message and exit 0.
# A failure means an empty folder looks like an error.
def test_empty_folder(ws, capsys):
    empty = ws.root / "empty"
    empty.mkdir()
    assert ws.run(inputs=[empty]) == 0
    assert "No files to scrub." in capsys.readouterr().out


# Scenario: first run without --settings and no settings.ini yet.
# Protects: settings.ini is created from the example and used.
# A failure means a fresh install can't run.
def test_creates_default_settings(ws, capsys, monkeypatch):
    target = ws.root / "fresh-settings.ini"
    monkeypatch.setattr(cli, "DEFAULT_SETTINGS_FILE", target)
    assert cli.main([str(ws.inputs / "clients.csv"), "--dictionary", str(ws.dictionary),
                     "--out", str(ws.out)]) == 3
    assert target.exists()
    assert "Created fresh-settings.ini" in capsys.readouterr().out


# Scenario: the real `python -m scrubber` command in a separate process.
# Protects: the package entry point works.
# A failure means users can't start the tool the documented way.
def test_module_entry_point(ws):
    result = subprocess.run(
        [sys.executable, "-m", "scrubber", str(ws.inputs / "clients.csv"), "--settings", str(ws.settings)],
        capture_output=True, text=True, cwd=Path(__file__).resolve().parent.parent)
    assert result.returncode == 3, result.stderr
    assert "Summary: 1 scrubbed" in result.stdout


# Scenario: an account number appears unlabelled in an earlier file (and on
# an earlier sheet) and labelled only in a later file.
# Protects: every copy stays readable, no file fails, and one likely entry
# names all three files.
# A failure means unlabelled copies are missing from the list, or the owner
# has to judge the same number several times.
def test_unlabelled_copies_share_one_entry(ws):
    early = ws.root / "early"
    early.mkdir()
    (early / "a_first.csv").write_text("Ref\n55554444333\n")
    wb = openpyxl.Workbook()
    wb.active.append(["Plain"])
    wb.active.append([55554444333])
    wb.create_sheet("Second").append(["x"])
    wb.save(early / "b_book.xlsx")
    (early / "c_last.csv").write_text("Account Number\n55554444333\n")
    result = run_module.run_scrub([early], load_settings(ws.settings))
    assert result.exit_code == 3
    for path in (ws.out / "a_first.csv", ws.out / "b_book.xlsx", ws.out / "c_last.csv"):
        assert "55554444333" in output_text(path)
    [suspect] = result.suspects
    assert (suspect.number, suspect.reason) == ("55554444333", "column")
    assert [name for name, _ in suspect.places] == ["a_first.csv", "b_book.xlsx", "c_last.csv"]


# Scenario: a file named after an unlisted account that is only labelled
# inside the file ("Statement 98765432.csv" containing "Account 98765432").
# Protects: the output keeps the name, the screen masks it, and the entry
# names the file name as a place.
# A failure means the owner isn't told that a file name holds an account, or
# the full number is shown.
def test_unlisted_account_in_name_is_listed(ws, capsys):
    (ws.inputs / "Statement 98765432.csv").write_text("Account 98765432\n")
    assert ws.run() == 3
    assert "98765432" not in capsys.readouterr().out
    assert (ws.out / "Statement 98765432.csv").exists()
    result = run_module.run_scrub([ws.inputs], load_settings(ws.settings))
    [suspect] = [s for s in result.suspects if s.number == "98765432"]
    assert suspect.reason == "label"
    assert "file name" in [place for _, place in suspect.places]


# Scenario: file names holding an account with letters, joined with "-", "_"
# or nothing, while it is not in the dictionary and after it was added.
# Protects: the whole value is listed, never just its digits (that would be
# another account); once added, it is replaced whole however it is written.
# A failure means the owner approves a wrong number, which is then replaced
# in every file, or half of an account is replaced.
@pytest.mark.parametrize("name, listed", [
    ("Account ab-7654321", "ab-7654321"), ("ab-7654321", "ab-7654321"),
    ("Account AB7654321", "AB7654321"), ("Statement-ab-7654321", "ab-7654321"),
    ("Account 12-ab-34567", "12-ab-34567"), ("Statement-7654321", "7654321"), ("Acct-7654321", "7654321"),
])
def test_lettered_accounts_in_names(ws, name, listed):
    source = ws.root / "names" / f"{name}.csv"
    source.parent.mkdir()
    source.write_text("x\n")
    settings = load_settings(ws.settings)
    plain = listed.replace("-", "")  # how the list writes every number
    assert [s.number for s in run_module.run_scrub([source], settings).suspects] == [plain]
    write_dictionary(ws.dictionary, [(plain.upper(), "ACCT1")])
    result = run_module.run_scrub([source], settings)
    assert result.suspects == [] and result.outputs == [ws.out / f"{name.replace(listed, 'ACCT1')}.csv"]


# Scenario: AB7654321 is in the dictionary; names write it with "_" or beside
# another word.
# Protects: it is replaced whole there too.
# A failure means a listed account stays readable in a file name.
@pytest.mark.parametrize("name, expected", [
    ("AB_7654321", "ACCT1"), ("ab-7654321_March", "ACCT1_March"), ("Statement_AB7654321", "Statement_ACCT1"),
])
def test_listed_lettered_account_in_names(ws, name, expected):
    write_dictionary(ws.dictionary, [("AB7654321", "ACCT1")])
    source = ws.root / f"{name}.csv"
    source.write_text("x\n")
    assert ws.run(inputs=[source]) == 0
    assert (ws.out / f"{expected}.csv").exists()


# Scenario: a file whose name holds a code with letters that looks like an
# account; its output can't be put in place.
# Protects: the error message masks the code, not only runs of digits.
# A failure means an error message gives away an account number.
def test_errors_hide_codes_in_names(ws, capsys):
    source = ws.root / "Account A1B2C3D4E5F6.csv"
    source.write_text("x\n")
    assert ws.run("--out", str(ws.root), inputs=[source]) == 2
    err = capsys.readouterr().err
    assert "would overwrite" in err and "A1B2C3D4E5F6" not in err and "5F6.csv" in err
    (ws.out / source.name).mkdir(parents=True)
    assert ws.run(inputs=[source]) == 2
    err = capsys.readouterr().err
    assert "can't write" in err and "A1B2C3D4E5F6" not in err


# Scenario: runs that leave different things readable: a likely account; that
# and a broken file; only an unlabelled long number; only a possible SSN.
# Protects: exit code 3 for a likely account, 1 when a file failed, 0
# otherwise; a possible SSN still prints a warning.
# A failure means a script can't tell that accounts are still readable, or
# every run looks like a problem.
@pytest.mark.parametrize("files, code", [
    ({"a.csv": "Account 87654321\n"}, 3),
    ({"a.csv": "Account 87654321\n", "b.docx": "not a zip"}, 1),
    ({"a.csv": "Reference 87654321\n"}, 0),
    ({"a.csv": "Reference 212345678\n"}, 0),
])
def test_exit_codes(ws, capsys, files, code):
    folder = ws.root / "codes"
    folder.mkdir()
    for name, text in files.items():
        (folder / name).write_text(text)
    assert ws.run(inputs=[folder]) == code
    out = capsys.readouterr().out
    assert ("possible SSN" in out) == ("212345678" in files["a.csv"])


# Scenario: a run with unlisted accounts, one also in a file name, masked;
# then the same quietly.
# Protects: the Excel list beside the dictionary holds them in full, with IDs
# for all but the possible SSN, the
# screen says where it is, and the screen, error output and --report don't
# show one.
# A failure means full numbers end up in a log or a shared report, or the
# owner can't find the list.
@pytest.mark.parametrize("quiet", [[], ["--quiet"]])
def test_list_is_the_only_place_with_full_numbers(ws, capsys, quiet):
    (ws.inputs / "Account AB7654321.csv").write_text("Account 0099887766\n")
    (ws.inputs / "ref.csv").write_text("Note\n212345678\n")
    assert ws.run("--report", str(ws.root / "r.csv"), *quiet) == 3
    output = capsys.readouterr()
    shown = output.out + output.err + (ws.root / "r.csv").read_text(encoding="utf-8")
    assert not [n for n in ("AB7654321", "99887766", "87654321", "212345678") if n in shown]
    assert str(ws.root / "accounts.suspected.xlsx") in output.out
    rows = list(openpyxl.load_workbook(ws.root / "accounts.suspected.xlsx")["Suspected"].values)[2:]
    assert [row[:2] for row in rows] == [
        ("AB7654321", "ACCT4"), ("0099887766", "ACCT5"), ("87654321", "ACCT6"),
        ("212345678", None)]  # a possible SSN gets no ID


# Scenario: the list lies in the folder being scrubbed, given as a file, or
# where the --report file would go; and lists of other dictionaries as inputs.
# Protects: it is never scrubbed, and nothing else may take its place.
# A failure means full numbers are copied to the output folder, or another
# file is lost when the list is written.
def test_suspects_list_is_protected(ws, capsys):
    inner = write_dictionary(ws.inputs / "accounts.xlsx", SAMPLE_ROWS)
    found = ws.inputs / "accounts.suspected.xlsx"
    assert ws.run("--dictionary", str(inner)) == 3 and found.exists()
    assert ws.run("--dictionary", str(inner)) == 3
    assert not list(ws.out.rglob("*suspected*"))
    capsys.readouterr()
    assert ws.run("--dictionary", str(inner), inputs=[found]) == 0
    assert "No files to scrub." in capsys.readouterr().out
    other = ws.root / "elsewhere" / "accounts.suspected.xlsx"
    write_dictionary(other, SAMPLE_ROWS)
    before = found.read_bytes()
    # Another dictionary's list is no input either, given as a file or in a folder.
    write_dictionary(other.with_name("Old.Suspected.XLSX"), SAMPLE_ROWS)
    for given in (other, other.parent):
        assert ws.run("--dictionary", str(inner), "--out", str(ws.inputs), inputs=[given]) == 0
        assert "No files to scrub." in capsys.readouterr().out
    assert ws.run("--dictionary", str(inner), "--report", str(found)) == 2
    assert "--report would overwrite" in capsys.readouterr().err
    assert found.read_bytes() == before


# Scenario: a run finds suspects, then a run makes no copy: only a file of a type
# that isn't supported, or one that fails.
# Protects: the earlier list stays, since the earlier copies do; a later run
# that copies a clean file deletes it.
# A failure means the full numbers of what is still readable are lost.
def test_list_kept_when_nothing_was_copied(ws, capsys):
    assert ws.run() == 3
    found = ws.root / "accounts.suspected.xlsx"
    before = found.read_bytes()
    (ws.root / "note.txt").write_text("x")
    (ws.root / "broken.docx").write_bytes(b"not a zip")
    assert ws.run(inputs=[ws.root / "note.txt"]) == 0
    assert ws.run(inputs=[ws.root / "broken.docx"]) == 1
    assert found.read_bytes() == before and "Full list" not in capsys.readouterr().out.split("note.txt")[-1]
    (ws.root / "clean.csv").write_text("Note\nhello\n")
    assert ws.run(inputs=[ws.root / "clean.csv"]) == 0
    assert not found.exists()


# Scenario: the list can't be written (it is open in Excel on Windows), with
# an account number in the error.
# Protects: exit code 1 and an error with no full number; the report with its
# warning is still printed, and the scrubbed files stay.
# A failure means the owner isn't told what is readable, or a full number is
# shown in an error.
def test_list_write_failure(ws, capsys, monkeypatch):
    def fail(path, suspects):
        raise PermissionError("can't replace 87654321")

    monkeypatch.setattr(cli, "save_suspects_list", fail)
    assert ws.run("--report", str(ws.root / "r.csv")) == 1
    output = capsys.readouterr()
    assert "WARNING: 1 likely account number" in output.out and "Full list" not in output.out
    assert "list of suspected accounts not written" in output.err and "87654321" not in output.err
    assert (ws.out / "clients.csv").exists() and (ws.root / "r.csv").exists()


# Scenario: accounts with leading zeros, letters and dashes are listed; the
# owner copies columns A and B of those rows under the dictionary's own and
# runs again.
# Protects: the numbers are replaced with exactly those IDs, nothing likely
# is left (exit code 0), and the list is gone.
# A failure means the owner's approval doesn't work, or changes a number.
def test_copied_rows_work(ws, capsys):
    folder = ws.root / "approve"
    folder.mkdir()
    (folder / "a.csv").write_text(
        "Account Number\n0087654321\nab-7654321\n1234-567890\n12-CD-34567\n")
    assert ws.run(inputs=[folder]) == 3
    found = ws.root / "accounts.suspected.xlsx"
    copied = [row[:2] for row in openpyxl.load_workbook(found)["Suspected"].iter_rows(min_row=3)]
    book = openpyxl.load_workbook(ws.dictionary)
    for number, ident in copied:
        row = book.active.max_row + 1
        for column, cell in enumerate((number, ident), 1):
            pasted = book.active.cell(row=row, column=column, value=cell.value)
            pasted.number_format = cell.number_format
    book.save(ws.dictionary)
    assert ws.run(inputs=[folder]) == 0
    assert (ws.out / "a.csv").read_text() == "Account Number\nACCT4\nACCT5\nACCT6\nACCT7\n"
    assert not found.exists()


# Scenario: last3 mode with no dictionary file.
# Protects: the run stops and says that this mode needs one too.
# A failure means an old last-3 setup masks nothing and nobody notices.
def test_last3_needs_a_dictionary(ws, capsys):
    ws.dictionary.unlink()
    assert ws.run("--mode", "last3") == 2
    err = capsys.readouterr().err
    assert "dictionary not found" in err and "last 3 digits" in err
    assert not ws.out.exists()


# Scenario: --out points at an existing file, or at a folder that can't be
# created.
# Protects: a clean error and exit 2 instead of a traceback.
# A failure means a typo in --out crashes the tool.
def test_output_folder_problems(ws, capsys):
    not_a_folder = ws.root / "notadir"
    not_a_folder.write_text("x")
    assert ws.run("--out", str(not_a_folder)) == 2
    assert "output folder is an existing file" in capsys.readouterr().err
    assert ws.run("--out", str(not_a_folder / "sub")) == 2
    assert "can't create the output folder" in capsys.readouterr().err


# Scenario: an output or --report path that differs from an input only by
# letter case (the same file on macOS and Windows).
# Protects: path checks ignore case, so the original is never replaced.
# A failure means an original file is overwritten.
def test_report_path_differing_only_in_case_is_refused(ws, capsys):
    (ws.inputs / "keep.csv").write_text("Account 98765432\n")
    assert ws.run("--report", str(ws.inputs / "KEEP.csv")) == 2
    assert "--report would overwrite" in capsys.readouterr().err
    assert (ws.inputs / "keep.csv").read_text() == "Account 98765432\n"


# Scenario: --report in a folder that doesn't exist.
# Protects: refused up front with a clean message, before anything is written.
# A failure means a traceback after the outputs are already published.
def test_report_in_missing_folder_is_refused(ws, capsys):
    (ws.inputs / "a.csv").write_text("SSN 123-45-6789\n")
    assert ws.run("--report", str(ws.root / "nope" / "r.csv")) == 2
    assert "--report must be a file in a folder that exists" in capsys.readouterr().err
    assert not list(ws.out.rglob("*.csv"))


# Scenario: an SSN joined to a word with "_" in a file name, and two names
# that become the same once scrubbed.
# Protects: joined numbers are scrubbed from names; clashing names are
# numbered instead of refusing the run.
# A failure means SSNs survive in names, or such folders can't be scrubbed.
def test_joined_ssn_and_clashing_names(ws, capsys):
    (ws.inputs / "John_123-45-6789.csv").write_text("x\n")
    (ws.inputs / "SSN 234-56-7890.csv").write_text("x\n")
    (ws.inputs / "SSN 345-67-8901.csv").write_text("x\n")
    assert ws.run() == 3
    out = capsys.readouterr().out
    names = sorted(p.name for p in ws.out.rglob("*XXX*.csv"))
    assert names == ["John_XXX-XX-XXXX.csv", "SSN XXX-XX-XXXX (2).csv", "SSN XXX-XX-XXXX.csv"]
    for original in ("123-45-6789", "234-56-7890", "345-67-8901"):
        assert original not in out


# Scenario: a known account number written with a dash in a file name,
# alone and joined to a word with "_".
# Protects: a dash between digits stays part of the number, so the
# dictionary still matches it.
# A failure means "Acct 0000-12345.csv" keeps its account number.
@pytest.mark.parametrize("name, expected", [
    ("Acct 0000-12345.csv", "Acct ACCT1.csv"),
    ("Acct_0000-12345.csv", "Acct_ACCT1.csv"),
    ("SSN-123-45-6789.csv", "SSN-XXX-XX-XXXX.csv"),
])
def test_dashed_numbers_in_names(ws, capsys, name, expected):
    (ws.inputs / name).write_text("x\n")
    assert ws.run() == 3
    assert (ws.out / expected).exists()
    assert not (ws.out / name).exists()


# Scenario: the output folder sits inside the folder being scrubbed and
# holds an earlier output; --out names it with different letter case (the
# same folder on macOS).
# Protects: the output folder is still recognised and skipped.
# A failure means earlier outputs are scrubbed again as inputs, or a
# confusing refusal.
def test_output_folder_case_ignored(ws, capsys):
    earlier = ws.inputs / "out"
    earlier.mkdir()
    (earlier / "old.csv").write_text("x\n")
    if not (ws.inputs / "OUT").exists():
        pytest.skip("this file system is case-sensitive")
    assert ws.run("--out", str(ws.inputs / "OUT")) == 3
    assert "old.csv" not in capsys.readouterr().out
    assert not (earlier / "out").exists()


# Scenario: two spellings of the same path that differ only in letter case,
# compared on any operating system (including case-sensitive Linux CI).
# Protects: _path_key, which every path check uses, ignores case.
# A failure means outputs could overwrite originals on macOS/Windows
# without any test noticing on Linux.
def test_path_key_ignores_case(tmp_path):
    assert run_module._path_key(tmp_path / "Data" / "KEEP.csv") == run_module._path_key(tmp_path / "data" / "keep.csv")
    assert run_module._path_key(tmp_path / "a.csv") != run_module._path_key(tmp_path / "b.csv")


# Scenario: the --report file can't be written after the run (its folder
# vanished, or the disk is full).
# Protects: a clean error and exit 1; the scrubbed files stay published.
# A failure means a traceback, or a success code for a missing report.
def test_report_write_failure(ws, capsys, monkeypatch):
    def fail(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(cli, "write_report_csv", fail)
    assert ws.run("--report", str(ws.root / "r.csv")) == 1
    assert "report not written: disk full" in capsys.readouterr().err
    assert list(ws.out.rglob("*.csv"))


# Scenario: the shared run function, called directly as the page does.
# Protects: it reports where each output went (None for skipped files) and
# the same exit code as the command line.
# A failure means the page links to the wrong file, or to none.
def test_run_scrub_outputs(ws):
    from scrubber.run import run_scrub

    result = run_scrub([ws.inputs], load_settings(ws.settings))
    assert result.exit_code == 3 and result.error == ""
    pairs = dict(zip((r.name for r in result.reports), result.outputs))
    assert pairs["readme.txt"] is None
    assert pairs["clients.csv"] == ws.out / "clients.csv" and pairs["clients.csv"].exists()


# Scenario: the scrubbed files can't be moved into the output folder (an
# earlier output is open in Excel on Windows, or a folder has its name).
# Protects: a clean "nothing done" result saying that running again is safe,
# instead of a traceback; the dictionary isn't mentioned, since no run changes it.
# A failure means a crash with no explanation, or a false alarm about the
# dictionary.
def test_publish_failure(ws, capsys):
    (ws.out / "clients.csv").mkdir(parents=True)  # a folder where an output goes
    assert ws.run() == 2
    err = capsys.readouterr().err
    assert "couldn't put the scrubbed files in the output folder" in err
    assert "can't write clients.csv" in err and ".scrubbing-" not in err
    assert "running again is safe" in err and "dictionary" not in err
    ws.assert_inputs_unchanged()


# Scenario: a file named with a long number that stays in its output name; the
# output would replace the original, then can't be moved into place.
# Protects: both error messages name the file with the number masked, as the
# report does.
# A failure means an error message gives away an account number.
def test_errors_hide_numbers_in_names(ws, capsys):
    source = ws.inputs / "Ref 55443322.csv"
    source.write_text("x\n")
    assert ws.run("--out", str(ws.inputs), inputs=[source]) == 2
    err = capsys.readouterr().err
    assert "output Ref *****322.csv would overwrite" in err and "55443322" not in err
    (ws.out / source.name).mkdir(parents=True)
    assert ws.run(inputs=[source]) == 2
    err = capsys.readouterr().err
    assert "can't write Ref *****322.csv" in err and "55443322" not in err


# Scenario: a crashed run left a staging folder (with unscrubbed copies)
# whose .alive marker went stale.
# Protects: the next command-line run deletes it before starting.
# A failure means unscrubbed copies stay in the output folder for good.
def test_cli_removes_crash_leftovers(ws):
    import os

    leftover = ws.out / ".scrubbing-crashed"
    leftover.mkdir(parents=True)
    (leftover / "copy.csv").write_text("SSN 123-45-6789")
    stale = run_module.time.time() - run_module.STALE_SECONDS - 60
    os.utime(leftover, (stale, stale))
    assert ws.run() == 3
    assert not leftover.exists()
    assert not [p for p in ws.out.iterdir() if p.name.startswith(".scrubbing-")]
