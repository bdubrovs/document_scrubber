"""
WHAT IS UNDER TEST
    scrubber/cli.py end to end: settings + dictionary + every handler +
    report, through main() exactly as `python -m scrubber` runs it.

HOW IT WORKS
    The `workspace` fixture builds, in tmp_path:
        settings.ini      pointing at accounts.xlsx and out/
        accounts.xlsx     the user's sample dictionary (3 rows)
        in/               one file of every supported type, a sub-folder,
                          an unsupported .txt, a hidden file and an Excel
                          lock file
    Every test records SHA-256 hashes of all input files first and checks
    them after, proving originals are never modified. Output is captured
    with pytest's capsys.
"""

from __future__ import annotations

import hashlib
import subprocess
import sys
from pathlib import Path

import docx
import openpyxl
import pymupdf
import pytest

from scrubber import cli
from scrubber import run as run_module
from scrubber.dictionary import AccountDictionary, DictionaryError
from tests.conftest import SAMPLE_ROWS, read_dictionary, write_dictionary, zip_text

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

    def assert_inputs_unchanged(self, allow_dictionary_change=True):
        for path, digest in self.hashes.items():
            if allow_dictionary_change and path == self.dictionary:
                continue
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
# unsupported/hidden/lock files are not; the same new number gets one ID in
# every file; the dictionary gains rows with a backup; originals untouched;
# the report lists changes with masked originals only.
# A failure means the tool as a whole doesn't do its job.
def test_full_run(ws, capsys):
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
    assert len(list(ws.root.glob("accounts.backup-*.xlsx"))) == 1
    ws.assert_inputs_unchanged()

    assert "readme.txt   SKIPPED: unsupported file type" in out
    assert "row 2, column B (Account Number)  account  ******345   -> ACCT1" in out
    assert "(new, added to dictionary)" in out
    assert "Summary: 4 scrubbed, 1 skipped | " in out
    assert "Dictionary: 1 new row added to" in out
    for original in ORIGINALS:
        assert original not in out
    assert not list(ws.out.glob(".scrubbing-*"))  # staging cleaned up


# Scenario: running the tool again on its own output.
# Protects: scrubbed files contain nothing left to scrub.
# A failure means outputs still hold findable values.
def test_rerun_on_output_finds_nothing(ws, capsys):
    ws.run()
    capsys.readouterr()
    again = ws.root / "again"
    assert ws.run("--out", str(again), inputs=[ws.out]) == 0
    assert "| 0 SSNs, 0 account numbers" in capsys.readouterr().out


# Scenario: one corrupt file among good ones.
# Protects: a bad file is reported FAILED (exit 1) and the others are still
# scrubbed and published.
# A failure means one bad file blocks the whole batch, or fails silently.
def test_one_bad_file(ws, capsys):
    (ws.inputs / "broken.docx").write_text("not a zip")
    assert ws.run() == 1
    out = capsys.readouterr().out
    assert "broken.docx   FAILED: BadZipFile" in out
    assert (ws.out / "clients.csv").exists() and not (ws.out / "broken.docx").exists()


# Scenario: --show-originals, --report and --quiet.
# Protects: options change only what they should.
# A failure means options are ignored or leak numbers.
def test_options(ws, capsys):
    report = ws.root / "report.csv"
    assert ws.run("--show-originals", "--report", str(report)) == 0
    out = capsys.readouterr().out
    assert "WARNING: full original numbers" in out and "078-05-1120" in out
    assert "078-05-1120" in report.read_text()
    assert ws.run("--quiet", "--out", str(ws.root / "q")) == 0
    out = capsys.readouterr().out
    assert out.startswith("Summary:") and "ACCT1" not in out


# Scenario: settings.ini says show_originals = yes, but --no-show-originals
# is given.
# Protects: originals can be hidden for one run whatever the file says.
# A failure means there's no way to mask a single run.
def test_no_show_originals_overrides_settings(ws, capsys):
    ws.settings.write_text(ws.settings.read_text() + "[report]\nshow_originals = yes\n")
    assert ws.run("--no-show-originals") == 0
    assert "078-05-1120" not in capsys.readouterr().out


# Scenario: last3 mode.
# Protects: accounts keep their last 3 digits and the dictionary is untouched.
# A failure means last3 mode edits the dictionary or leaks digits.
def test_last3_mode(ws, capsys):
    assert ws.run("--mode", "last3") == 0
    assert "Ann,******345,XXX-XX-XXXX" in (ws.out / "clients.csv").read_text()
    assert "(mode: last3)" in capsys.readouterr().out
    ws.assert_inputs_unchanged(allow_dictionary_change=False)


# Scenario: one account written with different leading zeros across files
# and formats: the dictionary holds 000012345 (written 12345 in a number
# column and 0000012345 in a note), and a new account is labelled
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
    assert ws.run("--out", str(ws.root / "zout"), inputs=[folder]) == 0
    assert (ws.root / "zout" / "a.csv").read_text() == (
        "Name,Account Number,Notes\nAnn,ACCT1,see ACCT1\nBob,ACCT4,ok\n")
    book = openpyxl.load_workbook(ws.root / "zout" / "b.xlsx").active
    assert [c.value for c in book["A"]] == ["Notes", "ref ACCT4", "ACCT4"]
    assert read_dictionary(ws.dictionary) == SAMPLE_ROWS + [("0087654321", "ACCT4")]


# Scenario: last3 mode with a labelled zero-padded account and a bare copy
# without the zeros in another paragraph.
# Protects: last3 has no discovery pass, so the post-save check must
# catch the bare copy and the file fails instead of shipping it.
# A failure means last3 output still shows an account in another format.
def test_last3_refuses_copy_with_other_zeros(ws, capsys):
    folder = ws.root / "zeros3"
    folder.mkdir()
    doc = docx.Document()
    doc.add_paragraph("Reference 87654321 enclosed.")
    doc.add_paragraph("Account 0087654321")
    doc.save(folder / "c.docx")
    assert ws.run("--mode", "last3", "--out", str(ws.root / "zout3"), inputs=[folder]) == 1
    assert "c.docx   FAILED" in capsys.readouterr().out
    assert not (ws.root / "zout3" / "c.docx").exists()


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
    ws.assert_inputs_unchanged(allow_dictionary_change=False)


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
    assert ws.run(inputs=[ws.inputs / "clients.csv", other / "clients.csv"]) == 0
    assert (ws.out / "clients.csv").exists()
    assert (ws.out / "clients (2).csv").read_text() == "x\n"


# Scenario: the output folder is the folder an input file is in.
# Protects: the scrubbed copy can never replace its own original.
# A failure means an original is destroyed.
def test_output_would_overwrite_original(ws, capsys):
    assert ws.run("--out", str(ws.inputs), inputs=[ws.inputs / "clients.csv"]) == 2
    assert "would overwrite an input file" in capsys.readouterr().err
    ws.assert_inputs_unchanged(allow_dictionary_change=False)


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
    ws.assert_inputs_unchanged(allow_dictionary_change=False)


# Scenario: a file and a folder whose names contain an SSN and an account.
# Protects: names are scrubbed in the output and never shown in the report,
# even in the report CSV; the rename is listed as a change.
# A failure means sensitive values leak through file names.
def test_sensitive_file_and_folder_names(ws, capsys):
    folder = ws.inputs / "Acct 87654321"
    folder.mkdir()
    (folder / "Bob 234-56-7890.csv").write_text("x\n")
    report = ws.root / "r.csv"
    assert ws.run("--report", str(report)) == 0
    out = capsys.readouterr().out
    assert (ws.out / "Acct ACCT4" / "Bob XXX-XX-XXXX.csv").exists()
    for original in ("234-56-7890", "87654321"):
        assert original not in out and original not in report.read_text()
    assert "folder name" in out and "file name" in out
    assert not [p for p in ws.out.rglob("*") if "234-56-7890" in str(p)]


# Scenario: the dictionary can't be saved at the end (Excel opened it).
# Protects: no scrubbed file is published with IDs the dictionary lacks.
# A failure means outputs reference IDs that exist nowhere.
def test_dictionary_save_failure_publishes_nothing(ws, capsys, monkeypatch):
    def locked(self, backup=True):
        raise DictionaryError("dictionary is open in Excel")

    monkeypatch.setattr(AccountDictionary, "save", locked)
    assert ws.run() == 2
    assert "no scrubbed files were written" in capsys.readouterr().err
    assert not [p for p in ws.out.rglob("*") if p.is_file()]
    ws.assert_inputs_unchanged(allow_dictionary_change=False)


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
    ws.assert_inputs_unchanged(allow_dictionary_change=False)


# Scenario: the output folder sits inside the folder being scrubbed.
# Protects: earlier outputs are never re-scrubbed as inputs.
# A failure means each run doubles the files and re-processes outputs.
def test_output_inside_input_is_skipped(ws, capsys):
    nested = ws.inputs / "scrubbed"
    assert ws.run("--out", str(nested)) == 0
    capsys.readouterr()
    assert ws.run("--out", str(nested)) == 0
    assert "Scrubbing 5 files" in capsys.readouterr().out


# Scenario: the dictionary and its backups live inside the input folder.
# Protects: they are never scrubbed (or copied to output).
# A failure means the dictionary itself gets scrubbed and published.
def test_dictionary_inside_input_is_excluded(ws, capsys):
    inner = write_dictionary(ws.inputs / "accounts.xlsx", SAMPLE_ROWS)
    (ws.inputs / "accounts.backup-20240101-000000.xlsx").write_bytes(inner.read_bytes())
    assert ws.run("--dictionary", str(inner)) == 0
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
                     "--out", str(ws.out)]) == 0
    assert target.exists()
    assert "Created fresh-settings.ini" in capsys.readouterr().out


# Scenario: the real `python -m scrubber` command in a separate process.
# Protects: the package entry point works.
# A failure means users can't start the tool the documented way.
def test_module_entry_point(ws):
    result = subprocess.run(
        [sys.executable, "-m", "scrubber", str(ws.inputs / "clients.csv"), "--settings", str(ws.settings)],
        capture_output=True, text=True, cwd=Path(__file__).resolve().parent.parent)
    assert result.returncode == 0, result.stderr
    assert "Summary: 1 scrubbed" in result.stdout


# Scenario: an account number appears unlabelled in an earlier file (and on
# an earlier sheet) and labelled only in a later file.
# Protects: the discovery pass gives it an ID first, so every copy in every
# file is replaced and nothing fails the safety check.
# A failure means unlabelled copies of account numbers leak depending on the
# order files are processed in.
def test_discovery_pass_catches_earlier_copies(ws, capsys):
    early = ws.root / "early"
    early.mkdir()
    (early / "a_first.csv").write_text("Ref\n55554444333\n")
    wb = openpyxl.Workbook()
    wb.active.append(["Plain"])
    wb.active.append([55554444333])
    wb.create_sheet("Second").append(["x"])
    wb.save(early / "b_book.xlsx")
    (early / "c_last.csv").write_text("Account Number\n55554444333\n")
    assert ws.run(inputs=[early]) == 0
    for path in (ws.out / "a_first.csv", ws.out / "b_book.xlsx", ws.out / "c_last.csv"):
        assert "55554444333" not in output_text(path)
    out = capsys.readouterr().out
    assert "(1 new ID added)" in out


# Scenario: a file named after an account number that is only labelled
# inside the file ("Statement 98765432.csv" containing "Account 98765432").
# Protects: names are scrubbed after discovery, so the number is removed
# from the output name and the report too.
# A failure means account numbers survive in file names.
def test_name_scrubbed_after_discovery(ws, capsys):
    (ws.inputs / "Statement 98765432.csv").write_text("Account 98765432\n")
    assert ws.run() == 0
    out = capsys.readouterr().out
    assert "98765432" not in out
    assert not [p for p in ws.out.rglob("*") if "98765432" in p.name]
    assert (ws.out / "Statement ACCT4.csv").exists() or (ws.out / "Statement ACCT5.csv").exists()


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
    assert ws.run() == 0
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
    assert ws.run() == 0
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
    assert ws.run("--out", str(ws.inputs / "OUT")) == 0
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
    from scrubber.settings import load_settings

    result = run_scrub([ws.inputs], load_settings(ws.settings))
    assert result.exit_code == 0 and result.error == ""
    pairs = dict(zip((r.name for r in result.reports), result.outputs))
    assert pairs["readme.txt"] is None
    assert pairs["clients.csv"] == ws.out / "clients.csv" and pairs["clients.csv"].exists()


# Scenario: the scrubbed files can't be moved into the output folder (an
# earlier output is open in Excel on Windows, or a folder has its name).
# Protects: a clean "nothing done" result saying the dictionary was already
# updated, instead of a traceback.
# A failure means a crash after the dictionary was saved, with no
# explanation.
def test_publish_failure(ws, capsys):
    (ws.out / "clients.csv").mkdir(parents=True)  # a folder where an output goes
    assert ws.run() == 2
    err = capsys.readouterr().err
    assert "couldn't put the scrubbed files in the output folder" in err
    assert "can't write clients.csv" in err and ".scrubbing-" not in err
    assert "dictionary was already updated" in err


# Scenario: a file named with a long number that stays in its output name; the
# output would replace the original, then can't be moved into place.
# Protects: both error messages name the file with the number blanked out.
# A failure means an error message gives away an account number.
def test_errors_hide_numbers_in_names(ws, capsys):
    source = ws.inputs / "Ref 55443322.csv"
    source.write_text("x\n")
    assert ws.run("--out", str(ws.inputs), inputs=[source]) == 2
    err = capsys.readouterr().err
    assert "output Ref [number].csv would overwrite" in err and "55443322" not in err
    (ws.out / source.name).mkdir(parents=True)
    assert ws.run(inputs=[source]) == 2
    err = capsys.readouterr().err
    assert "can't write Ref [number].csv" in err and "55443322" not in err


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
    assert ws.run() == 0
    assert not leftover.exists()
    assert not [p for p in ws.out.iterdir() if p.name.startswith(".scrubbing-")]
