"""
WHAT IS UNDER TEST
    The whole tool as a person uses it: the real programs started as
    separate processes (`python -m scrubber` and `python -m scrubber.ui`),
    run over a realistic set of files of every supported type, with no
    shortcuts into the code. These are the release checks for merging dev
    into main.

HOW IT WORKS
    * build_corpus() writes, into tmp_path, a seeded (repeatable) set of
      made-up client records spread across a CSV, a two-sheet Excel
      workbook, a Word letter (header, footer, table, a number split across
      formatting runs) and a four-page PDF (three pages of lines, one with
      a table). It returns the ground truth:
      every planted SSN and account number (all must disappear) and every
      look-alike number (phones, dates, amounts, ZIP codes, order numbers;
      all must survive untouched). Its accounts are already in the
      dictionary, as only those are replaced; one test takes them out again.
    * leaks() reads EVERYTHING in an output file, not just what a library
      shows: every part inside .docx/.xlsx zips, and for PDFs the page text,
      every internal stream and the raw bytes.
    * The child processes run with tests/offline_guard on PYTHONPATH, so
      Python's own sitecustomize hook blocks every network connection
      except to this computer, exactly like conftest.py does in-process.
    * The page test talks to the real page server over 127.0.0.1 with the
      same requests the page's script sends.
    * The page is stopped with a real interrupt, as Ctrl+C does. Windows
      can't send Ctrl+C to one child process, so there the test sends
      Ctrl+Break, which START_PAGE makes Python treat the same way.
"""

from __future__ import annotations

import csv
import hashlib
import http.client
import json
import os
import queue
import random
import re
import shutil
import signal
import subprocess
import sys
import threading
import urllib.parse
import zipfile
from dataclasses import replace
from pathlib import Path

import docx
import openpyxl
import pymupdf
import pytest
from docx.shared import Pt

from scrubber.run import EXIT_STILL_READABLE, run_scrub
from scrubber.scrub import mask_account
from scrubber.settings import load_settings
from tests.conftest import (
    SAMPLE_ROWS,
    approve_found,
    draw_table,
    read_dictionary,
    write_dictionary,
)
from tests.test_word_handler import _add_parts

ROOT = Path(__file__).resolve().parent.parent
GUARD = Path(__file__).resolve().parent / "offline_guard"
SEED = 20261218
KNOWN_IDS = {"000012345": "ACCT1", "000023456": "ACCT2", "000034567": "ACCT3"}


# --------------------------------------------------------------- the corpus
class Corpus:
    """The files of one test and what each must and must not contain.

    sensitive   every planted SSN / account number, as written in the files
    survivors   look-alike numbers that must come through unchanged
    accounts    the account numbers used besides the sample dictionary's
    csv_rows    the CSV's data rows as written: (name, account, ssn, ...)
    """

    def __init__(self, root: Path):
        self.root = root
        self.inputs = root / "in"
        self.out = root / "out"
        self.sensitive = set()
        self.survivors = set()
        self.accounts = set()
        self.csv_rows = []
        self.xlsx_rows = []


def _ssn(rng: random.Random) -> str:
    """A random SSN that is valid (so the tool must catch it), dashed."""
    area = rng.choice([a for a in range(1, 900) if a != 666])
    return f"{area:03d}-{rng.randint(1, 99):02d}-{rng.randint(1, 9999):04d}"


def _digits(rng: random.Random, length: int) -> str:
    """A random number of exactly `length` digits, not starting with 0."""
    return str(rng.randint(1, 9)) + "".join(str(rng.randint(0, 9)) for _ in range(length - 1))


def build_corpus(root: Path, seed: int = SEED) -> Corpus:
    """Write the settings, dictionary and input files; return the ground truth.

    Every value is made up. Lengths are chosen so a planted value can never
    be a piece of a survivor: accounts have 8, 10, 11 or 12 digits, order
    numbers 7, ZIP codes 5, phones 10 written with punctuation.
    """
    rng = random.Random(seed)
    corpus = Corpus(root)
    corpus.inputs.mkdir(parents=True)
    (root / "settings.ini").write_text(
        "[paths]\ndictionary = accounts.xlsx\noutput_folder = out\n", encoding="utf-8")

    new_accounts = sorted({_digits(rng, rng.choice([8, 10, 11, 12])) for _ in range(15)})

    def account() -> str:
        """Mostly new accounts (repeated across files), sometimes a known one."""
        if rng.random() < 0.8:
            chosen = rng.choice(new_accounts)
            corpus.accounts.add(chosen)
            return chosen
        return rng.choice(list(KNOWN_IDS))

    def survivors() -> tuple:
        """A phone, a date, an amount, a ZIP code and an order number."""
        return (f"({rng.randint(201, 989)}) {rng.randint(201, 989)}-{rng.randint(1000, 9999)}",
                  f"2026-{rng.randint(1, 12):02d}-{rng.randint(1, 28):02d}",
                  f"${rng.randint(1000, 999999):,}.{rng.randint(0, 99):02d}",
                  f"{rng.randint(10000, 99999)}",
                  f"Order {_digits(rng, 7)}")

    def keep(*values) -> None:
        """Record look-alikes written to a file; each must survive."""
        corpus.survivors.update(values)

    # CSV: account and SSN columns, plus look-alikes in their own columns.
    with open(corpus.inputs / "clients.csv", "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["Name", "Account Number", "SSN", "Phone", "Date", "Amount", "ZIP", "Notes"])
        for n in range(40):
            acct, ssn = account(), _ssn(rng)
            if n % 5 == 0:
                ssn = ssn.replace("-", "")  # plain 9 digits: caught by the SSN column
            row = [f"Client {n}", acct, ssn, *survivors()]
            keep(*row[3:])
            corpus.sensitive.update([acct, ssn])
            corpus.csv_rows.append(row)
            writer.writerow(row)

    # Excel: two sheets; half the account numbers stored as numbers, the way
    # Excel stores pasted values; an SSN inside a free-text note.
    workbook = openpyxl.Workbook()
    first = workbook.active
    first.title = "Accounts"
    first.append(["Customer", "Acct No", "Phone", "Amount"])
    for n in range(30):
        acct = account()
        phone, _, amount, _, _ = survivors()
        keep(phone, amount)
        value = int(acct) if n % 2 and not acct.startswith("0") else acct
        first.append([f"Customer {n}", value, phone, amount])
        corpus.xlsx_rows.append(acct)
        corpus.sensitive.add(acct)
    second = workbook.create_sheet("Notes")
    second.append(["Note"])
    for n in range(10):
        ssn = _ssn(rng)
        _, date, _, zip_code, order = survivors()
        keep(date, zip_code, order)
        second.append([f"Called {date} about SSN {ssn}, ZIP {zip_code}, {order}."])
        corpus.sensitive.add(ssn)
    workbook.save(corpus.inputs / "workbook.xlsx")

    # Word: body, a table, a header and a footer, and one SSN split across
    # formatting runs (the way Word stores a partly bold number).
    document = docx.Document()
    section = document.sections[0]
    header_acct, footer_ssn = account(), _ssn(rng)
    section.header.paragraphs[0].text = f"Statement for account {header_acct}"
    section.footer.paragraphs[0].text = f"SSN on file: {footer_ssn}"
    corpus.sensitive.update([header_acct, footer_ssn])
    split_ssn = _ssn(rng)
    paragraph = document.add_paragraph("Customer SSN ")
    paragraph.add_run(split_ssn[:7])
    bold = paragraph.add_run(split_ssn[7:])
    bold.bold = True
    bold.font.size = Pt(12)
    corpus.sensitive.add(split_ssn)
    table = document.add_table(rows=1, cols=3)
    for cell, title in zip(table.rows[0].cells, ["Account", "SSN", "Phone"]):
        cell.text = title
    for _ in range(10):
        acct, ssn = account(), _ssn(rng)
        phone = survivors()[0]
        keep(phone)
        cells = table.add_row().cells
        cells[0].text, cells[1].text, cells[2].text = f"Account {acct}", ssn, phone
        corpus.sensitive.update([acct, ssn])
    date, amount = survivors()[1:3]
    keep(date, amount)
    document.add_paragraph(f"Payment of {amount} received on {date}.")
    document.save(corpus.inputs / "letter.docx")

    # PDF: three pages of statement lines, then a page with a table.
    pdf = pymupdf.open()
    for _ in range(3):
        page = pdf.new_page()
        y = 72
        for _ in range(5):
            acct, ssn = account(), _ssn(rng)
            phone, date, amount, _, _ = survivors()
            keep(phone, date, amount)
            page.insert_text((72, y), f"Acct {acct}  SSN {ssn}  {date}  {amount}  tel {phone}",
                             fontsize=9)
            corpus.sensitive.update([acct, ssn])
            y += 18
    # In reading order "Order No" and a date sit between "Account Number" and
    # each account, so these are found only by the heading above them.
    # Column x positions leave room for the longest number.
    page = pdf.new_page()
    rows = [("Date", "Account Number", "Order No")]
    for _ in range(8):
        acct, order = account(), _digits(rng, 7)
        date = survivors()[1]
        keep(date, order)
        rows.append((date, acct, order))
        corpus.sensitive.add(acct)
    draw_table(page, rows, (72, 200, 330))
    pdf.save(corpus.inputs / "statement.pdf")
    pdf.close()

    # A file whose name holds an SSN.
    name_ssn = _ssn(rng)
    (corpus.inputs / f"Ann {name_ssn}.csv").write_text("Name,SSN\nAnn,078-05-1120\n", encoding="utf-8")
    corpus.sensitive.update([name_ssn, "078-05-1120"])
    write_dictionary(root / "accounts.xlsx", with_ids(corpus.accounts))
    return corpus


def with_ids(accounts) -> list:
    """The sample dictionary's rows, then one per account: ACCT4, ACCT5 ..."""
    return SAMPLE_ROWS + [(number, f"ACCT{n}") for n, number in enumerate(sorted(accounts), 4)]


# ----------------------------------------------------------------- checking
def everything_in(path: Path) -> str:
    """All text an output file holds, including parts no viewer shows."""
    if path.suffix in (".docx", ".xlsx"):
        with zipfile.ZipFile(path) as archive:
            return "\n".join(archive.read(n).decode("utf-8", "replace") for n in archive.namelist())
    if path.suffix == ".pdf":
        document = pymupdf.open(path)
        parts = [page.get_text() for page in document]
        for xref in range(1, document.xref_length()):
            parts.append(document.xref_object(xref, compressed=False))
            if document.xref_is_stream(xref):
                parts.append((document.xref_stream(xref) or b"").decode("latin-1"))
        parts.append(str(document.metadata))
        document.close()
        parts.append(path.read_bytes().decode("latin-1"))
        return "\n".join(parts)
    return path.read_text(encoding="utf-8-sig")


def leaks(text: str, sensitive) -> list:
    """Planted values found in text, written as planted or as bare digits.

    A value counts as found only as a whole number (no digit right before
    or after it). One pass collects every whole number in the text, per
    shape (bare digits, or the planted value's own pattern of digits and
    separators), so this stays fast with tens of thousands of values.
    """
    forms = set()
    for value in sensitive:
        forms.update({value, re.sub(r"\D", "", value)})
    shapes = {re.sub(r"\d+", lambda m: r"\d+", re.escape(f)) for f in forms}
    present = set()
    for shape in shapes:
        # A lookahead, so overlapping places are all listed ("34-56" in "12-34-56").
        present.update(re.findall(rf"(?<!\d)(?=({shape})(?!\d))", text))
    return sorted(forms & present)


def digest(folder: Path) -> dict:
    """SHA-256 of every file under folder, by relative path."""
    return {p.relative_to(folder).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(folder.rglob("*")) if p.is_file()}


def content_of(path: Path):
    """What a file holds, minus the save time stamped inside it.

    PDFs embed their save time and a unique ID, so their page text is used.
    Office files are compared part by part, except docProps/core.xml, which
    holds the "last modified" time. Anything else is compared byte for byte.
    """
    if path.suffix == ".pdf":
        document = pymupdf.open(path)
        texts = [page.get_text() for page in document]
        document.close()
        return texts
    if path.suffix in (".docx", ".xlsx"):
        with zipfile.ZipFile(path) as archive:
            return {n: archive.read(n) for n in archive.namelist() if n != "docProps/core.xml"}
    return path.read_bytes()


def offline_env(root: Path) -> dict:
    """Environment for a child process: offline guard on, private temp folder."""
    env = dict(os.environ)
    parts = [str(GUARD), str(ROOT)] + [p for p in env.get("PYTHONPATH", "").split(os.pathsep) if p]
    env["PYTHONPATH"] = os.pathsep.join(parts)
    temp = root / "tmp"
    temp.mkdir(exist_ok=True)
    for name in ("TMPDIR", "TEMP", "TMP"):
        env[name] = str(temp)
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def run_cli(corpus: Corpus, *args) -> subprocess.CompletedProcess:
    """Run `python -m scrubber` in its own process, the way a person does."""
    command = [sys.executable, "-m", "scrubber", *args, "--settings", str(corpus.root / "settings.ini")]
    return subprocess.run(command, cwd=corpus.root, env=offline_env(corpus.root),
                          capture_output=True, text=True, encoding="utf-8", timeout=300)


def dictionary_ids(path: Path) -> dict:
    """Dictionary rows as {number without leading zeros: ID}."""
    return {str(number).lstrip("0"): ident for number, ident in read_dictionary(path)}


@pytest.fixture
def corpus(tmp_path):
    """A fresh made-up set of files, settings and dictionary in tmp_path."""
    return build_corpus(tmp_path)


# -------------------------------------------------------------------- tests
# Scenario: the offline guard used by every child process in this file.
# Protects: the end-to-end runs below really are offline, so a passing run
# proves the tool never needs the network.
# A failure means the guard is not active and the offline claim is untested.
def test_offline_guard_blocks_child_network(tmp_path):
    code = ("import socket\n"
            "try:\n    socket.create_connection(('192.0.2.1', 80), timeout=1)\n"
            "except RuntimeError as e:\n    print('blocked', e)\n")
    done = subprocess.run([sys.executable, "-c", code], env=offline_env(tmp_path),
                          capture_output=True, text=True, timeout=60)
    assert "blocked" in done.stdout, done.stderr


# Scenario: the real command line over a realistic folder of every file type.
# Protects: nothing planted survives anywhere in any output (including file
# names, hidden zip parts, PDF streams, the screen and the CSV report);
# every look-alike survives; originals are untouched; nothing is left in
# the temp or staging folders.
# A failure means sensitive data could leave the computer in a "scrubbed" file.
def test_cli_scrubs_everything_offline(corpus):
    before = digest(corpus.inputs)
    done = run_cli(corpus, "in", "--report", "report.csv")
    assert done.returncode == 0, done.stdout + done.stderr

    produced = sorted(digest(corpus.out))
    assert produced == ["Ann XXX-XX-XXXX.csv", "clients.csv", "letter.docx",
                        "statement.pdf", "workbook.xlsx"]
    for path in corpus.out.iterdir():
        assert leaks(everything_in(path), corpus.sensitive) == [], path.name
    assert leaks(done.stdout + done.stderr, corpus.sensitive) == []
    assert leaks((corpus.root / "report.csv").read_text(encoding="utf-8-sig"), corpus.sensitive) == []

    text = "\n".join(everything_in(p) for p in corpus.out.iterdir())
    readable = "\n".join(pymupdf.open(corpus.out / "statement.pdf")[i].get_text() for i in range(4))
    readable += (corpus.out / "clients.csv").read_text(encoding="utf-8")
    for value in corpus.survivors:
        assert value in text or value in readable, f"look-alike {value!r} was changed"

    assert digest(corpus.inputs) == before
    assert not list(corpus.out.glob(".scrubbing-*"))
    assert not list((corpus.root / "tmp").iterdir())
    assert "Summary: 5 scrubbed" in done.stdout


# Scenario: the same account numbers appear across all four file types.
# Protects: each gets the ID its dictionary row says, in every file; the
# dictionary isn't changed or backed up.
# A failure means files from one run disagree about which client is which.
def test_ids_are_consistent_across_files(corpus):
    before = (corpus.root / "accounts.xlsx").read_bytes()
    assert run_cli(corpus, "in").returncode == 0
    assert (corpus.root / "accounts.xlsx").read_bytes() == before
    assert not list(corpus.root.glob("accounts.backup-*.xlsx"))
    ids = dictionary_ids(corpus.root / "accounts.xlsx")

    with open(corpus.out / "clients.csv", newline="", encoding="utf-8") as handle:
        scrubbed = list(csv.reader(handle))[1:]
    assert len(scrubbed) == len(corpus.csv_rows)
    for original, row in zip(corpus.csv_rows, scrubbed):
        assert row[1] == ids[original[1].lstrip("0")]
        assert row[2] == "XXX-XX-XXXX"
        assert row[3:7] == original[3:7]  # phone, date, amount, ZIP unchanged

    sheet = openpyxl.load_workbook(corpus.out / "workbook.xlsx").worksheets[0]
    cells = [r[1] for r in sheet.iter_rows(min_row=2, values_only=True)]
    assert cells == [ids[a.lstrip("0")] for a in corpus.xlsx_rows]


# Scenario: a second run over the first run's files, and over fresh copies.
# Protects: the output holds nothing left to find; a later run gives the same
# output; the dictionary stays as it is.
# A failure means repeated runs disagree, or change the dictionary.
def test_second_run_finds_nothing_and_agrees(corpus):
    assert run_cli(corpus, "in").returncode == 0
    after_first = read_dictionary(corpus.root / "accounts.xlsx")

    again = run_cli(corpus, "out", "--out", "out2")
    assert again.returncode == 0, again.stdout + again.stderr
    assert "-> " not in again.stdout  # no replacement lines at all
    for path in (corpus.root / "out2").iterdir():
        assert leaks(everything_in(path), corpus.sensitive) == []

    copies = corpus.root / "copies"
    shutil.copytree(corpus.inputs, copies)
    assert run_cli(corpus, "copies", "--out", "out3").returncode == 0
    assert read_dictionary(corpus.root / "accounts.xlsx") == after_first
    # Same output as the first run (save times inside files aside).
    assert sorted(digest(corpus.out)) == sorted(digest(corpus.root / "out3"))
    for path in corpus.out.iterdir():
        assert content_of(path) == content_of(corpus.root / "out3" / path.name), path.name


# Scenario: the last-3-digits mode from the command line.
# Protects: dictionary accounts keep only their last 3 digits everywhere, SSNs
# are still replaced, and the dictionary is not touched.
# A failure means the alternative mode leaks numbers or edits the dictionary.
def test_last3_mode_end_to_end(corpus):
    dictionary = corpus.root / "accounts.xlsx"
    before = hashlib.sha256(dictionary.read_bytes()).hexdigest()
    done = run_cli(corpus, "in", "--mode", "last3")
    assert done.returncode == 0, done.stdout + done.stderr
    for path in corpus.out.iterdir():
        assert leaks(everything_in(path), corpus.sensitive) == [], path.name
    with open(corpus.out / "clients.csv", newline="", encoding="utf-8") as handle:
        rows = list(csv.reader(handle))[1:]
    for original, row in zip(corpus.csv_rows, rows):
        digits = re.sub(r"\D", "", original[1])
        assert row[1].endswith(digits[-3:]) and row[1].startswith("*")
    assert hashlib.sha256(dictionary.read_bytes()).hexdigest() == before


# Scenario: broken files mixed in with good ones.
# Protects: each bad file fails on its own with exit code 1; every good file
# is still scrubbed; no copy of a bad file reaches the output.
# A failure means one bad file could stop a run or slip through unscrubbed.
def test_bad_files_fail_alone(corpus):
    (corpus.inputs / "broken.docx").write_bytes(b"PK\x03\x04 not really a zip, SSN 078-05-1120")
    (corpus.inputs / "broken.pdf").write_bytes(b"%PDF-1.7 truncated SSN 078-05-1120")
    (corpus.inputs / "broken.xlsx").write_bytes(os.urandom(2048))
    (corpus.inputs / "empty.csv").write_bytes(b"")
    done = run_cli(corpus, "in")
    assert done.returncode == 1, done.stdout + done.stderr
    produced = {p.name for p in corpus.out.iterdir()}
    assert {"clients.csv", "letter.docx", "statement.pdf", "workbook.xlsx"} <= produced
    assert not produced & {"broken.docx", "broken.pdf", "broken.xlsx"}
    assert leaks(done.stdout + done.stderr, corpus.sensitive) == []
    assert "Traceback" not in done.stdout + done.stderr


# Scenario: the scrubbed files are opened again with the same libraries
# Excel/Word/PDF readers rely on.
# Protects: outputs are valid files with the same structure: same sheets and
# rows, same paragraphs and table size, same pages, same CSV rows.
# A failure means a "scrubbed" file is damaged or lost content.
def test_outputs_keep_their_structure(corpus):
    assert run_cli(corpus, "in").returncode == 0
    old, new = (openpyxl.load_workbook(f / "workbook.xlsx") for f in (corpus.inputs, corpus.out))
    assert old.sheetnames == new.sheetnames
    for name in old.sheetnames:
        assert old[name].max_row == new[name].max_row and old[name].max_column == new[name].max_column
    old, new = (docx.Document(str(f / "letter.docx")) for f in (corpus.inputs, corpus.out))
    assert len(old.paragraphs) == len(new.paragraphs)
    assert len(new.tables[0].rows) == len(old.tables[0].rows) == 11
    assert new.paragraphs[0].runs[-1].bold  # formatting of the split SSN kept
    for zip_file in ("letter.docx", "workbook.xlsx"):
        with zipfile.ZipFile(corpus.out / zip_file) as archive:
            assert archive.testzip() is None
    assert pymupdf.open(corpus.out / "statement.pdf").page_count == 4
    with open(corpus.out / "clients.csv", newline="", encoding="utf-8") as handle:
        assert len(list(csv.reader(handle))) == 41


# The table every titled file below holds, under two title rows and an empty
# row. Column 2 holds the accounts and column 3 the SSNs; the rest are
# look-alikes that must come through unchanged.
TITLED_HEADER = ["Order", "Account Number", "SSN", "Phone", "Date", "Amount", "ZIP", "Invoice"]


def _titled_rows(rng: random.Random, new_account: str) -> list:
    """Three data rows: a known account, new_account, and one with letters."""
    accounts = ["000012345", new_account, "CD" + _digits(rng, 7)]
    return [[_digits(rng, 8), account, _ssn(rng).replace("-", ""),
             f"555{rng.randint(1000000, 9999999)}", f"2026-01-{day:02d}",
             f"{rng.randint(1000000, 9999999)}.50", f"{rng.randint(10000, 99999)}-1234",
             f"INV-{_digits(rng, 8)}"]
            for day, account in enumerate(accounts, 10)]


def _titled_tables(folder: Path) -> dict:
    """Read the titled files' tables back as {file name: rows of text}."""
    with open(folder / "titled.csv", newline="", encoding="utf-8") as handle:
        tables = {"titled.csv": list(csv.reader(handle, delimiter=";"))}
    sheet = openpyxl.load_workbook(folder / "titled.xlsx").active
    tables["titled.xlsx"] = [["" if v is None else str(v) for v in row]
                             for row in sheet.iter_rows(values_only=True)]
    table = docx.Document(str(folder / "titled.docx")).tables[0]
    tables["titled.docx"] = [[cell.text for cell in row.cells] for row in table.rows]
    return tables


# Scenario: a CSV, a workbook and a Word table, each with title rows above
# the header and different accounts, next to columns of look-alikes; a second
# CSV has only a title mentioning accounts above a list of orders. The whole
# program runs over them, then over its own output, in both account modes.
# Protects: exactly the new accounts are listed as likely; with those
# approved, every account and SSN is replaced and nothing else changes; a
# second scrub changes nothing.
# A failure means accounts in bank exports go unlisted, or the owner is
# offered order numbers, dates and phones as accounts.
@pytest.mark.parametrize("mode", ["dictionary", "last3"])
def test_titled_files_end_to_end(tmp_path, mode):
    rng = random.Random(SEED + 2)
    corpus = Corpus(tmp_path)
    corpus.inputs.mkdir()
    write_dictionary(tmp_path / "accounts.xlsx", SAMPLE_ROWS)
    (tmp_path / "settings.ini").write_text(
        "[paths]\ndictionary = accounts.xlsx\noutput_folder = out\n", encoding="utf-8")

    # A different new account per file, so no file is helped by another one.
    data = {name: _titled_rows(rng, _digits(rng, 10))
            for name in ("titled.csv", "titled.docx", "titled.xlsx")}
    titles = [["Account Activity Report"], ["Export of 2026-01-15"], []]
    lines = [";".join(row) for row in titles + [TITLED_HEADER] + data["titled.csv"]]
    (corpus.inputs / "titled.csv").write_text("\n".join(lines) + "\n", encoding="utf-8")
    workbook = openpyxl.Workbook()
    for row in titles + [TITLED_HEADER] + data["titled.xlsx"]:
        workbook.active.append(row)
    workbook.save(corpus.inputs / "titled.xlsx")
    document = docx.Document()
    table = document.add_table(rows=0, cols=len(TITLED_HEADER))
    for row in titles + [TITLED_HEADER] + data["titled.docx"]:
        for cell, value in zip(table.add_row().cells, row):
            cell.text = value
    document.save(str(corpus.inputs / "titled.docx"))
    orders = "Account Statement 2026\nOrder No,Date,Amount\n" + "".join(
        f"{_digits(rng, 8)},2026-01-15,10.50\n" for _ in range(3))
    (corpus.inputs / "orders.csv").write_text(orders, encoding="utf-8")
    originals = _titled_tables(corpus.inputs)
    rows = [row for name in sorted(data) for row in data[name]]
    approved = approve_found([corpus.inputs], replace(load_settings(tmp_path / "settings.ini"), mode=mode))
    assert sorted(approved) == sorted({row[1] for row in rows} - {"000012345"})
    after_first = read_dictionary(tmp_path / "accounts.xlsx")

    done = run_cli(corpus, "in", "--mode", mode)
    assert done.returncode == 0, done.stdout + done.stderr

    planted = {row[1] for row in rows} | {row[2] for row in rows}
    for name in data:
        text = everything_in(corpus.out / name)
        assert leaks(text, planted) == [], name
        assert not [value for value in planted if value in text], name
    # Every other cell is exactly as it was.
    for name, table_rows in _titled_tables(corpus.out).items():
        for old, new in zip(originals[name], table_rows):
            if old[1:2] in ([], [""], ["Account Number"]):
                assert new == old, name
            else:
                assert [new[0], *new[3:]] == [old[0], *old[3:]], name
                assert new[1] != old[1] and new[2] == "XXX-XX-XXXX", name
        assert len(table_rows) == len(originals[name]) == 7
    assert (corpus.out / "orders.csv").read_text(encoding="utf-8") == orders

    again = run_cli(corpus, "out", "--out", "out2", "--mode", mode)
    assert again.returncode == 0, again.stdout + again.stderr
    assert "-> " not in again.stdout
    for path in corpus.out.iterdir():
        assert content_of(path) == content_of(tmp_path / "out2" / path.name), path.name
    assert read_dictionary(tmp_path / "accounts.xlsx") == after_first


# Scenario: titled CSV and Excel files with an empty row inside the account
# table, then a total, a row of words, or "Account closed", then two more
# accounts. Further files have a second table after the empty row, whose
# numbers are not accounts. All go through the whole program, twice, in both account modes.
# Protects: accounts below such a row are listed as likely, with letters too,
# and replaced once approved; the other tables' numbers are neither.
# A failure means accounts after a gap are missed without being listed.
@pytest.mark.parametrize("mode", ["dictionary", "last3"])
def test_gaps_in_titled_tables(tmp_path, mode):
    rng = random.Random(SEED + 3)
    corpus = Corpus(tmp_path)
    corpus.inputs.mkdir()
    write_dictionary(tmp_path / "accounts.xlsx", SAMPLE_ROWS)
    (tmp_path / "settings.ini").write_text(
        "[paths]\ndictionary = accounts.xlsx\noutput_folder = out\n", encoding="utf-8")
    middles = {"total": ["Total", "", "=SUM(C5:C5)"], "words": ["Savings", "n/a", "pending"],
               "closed": ["Eve", "Account closed", "none"]}
    # The label rows of tables that hold no accounts; the last one comes
    # right after a row of data, with no empty row of its own.
    others = {"orders": [["Order No", "Date", "Amount"]],
              "pending": [["Date", "Pending", "Available"]],
              "closed dates": [["Order", "Closed", "Amount"]],
              "blank label": [["Order No", "", "Amount"]],
              "after words": [["Savings", "n/a", "pending"], ["Order No", "Order Ref", "Amount"]]}
    accounts, orders = set(), set()
    for name in [*middles, *others]:
        for kind in ("csv", "xlsx"):
            first, second, third = _digits(rng, 10), _digits(rng, 10), "EF" + _digits(rng, 7)
            accounts.add(first)
            if name in others:
                orders.update([second, third])
                below = others[name] + [["1", second, "10.50"], ["2", third, "11.50"]]
            else:
                accounts.update([second, third])
                below = [middles[name], ["Cy", second, "12.50"], ["Di", third, "13.50"]]
            rows = [["First Example Bank", "", ""], ["Export", "", ""], ["", "", ""],
                    ["Client", "Account Number", "Amount"], ["Ada", first, "10.50"],
                    ["", "", ""]] + below
            if kind == "csv":
                with open(corpus.inputs / f"{name}.csv", "w", newline="", encoding="utf-8") as handle:
                    csv.writer(handle).writerows(rows)
            else:
                workbook = openpyxl.Workbook()
                for row in rows:
                    workbook.active.append([value or None for value in row])
                workbook.save(corpus.inputs / f"{name}.xlsx")

    approved = approve_found([corpus.inputs], replace(load_settings(tmp_path / "settings.ini"), mode=mode))
    assert sorted(approved) == sorted(accounts)
    done = run_cli(corpus, "in", "--mode", mode)
    assert done.returncode == 0, done.stdout + done.stderr
    everything = "\n".join(everything_in(path) for path in corpus.out.iterdir())
    assert not [value for value in accounts if value in everything]
    assert not [value for value in orders if value not in everything]
    for formula_file in ("total.csv", "total.xlsx"):
        assert "SUM(C5:C5)" in everything_in(corpus.out / formula_file)

    again = run_cli(corpus, "out", "--out", "out2", "--mode", mode)
    assert again.returncode == 0, again.stdout + again.stderr
    assert "-> " not in again.stdout
    for path in corpus.out.iterdir():
        assert content_of(path) == content_of(tmp_path / "out2" / path.name), path.name


# Scenario: a large CSV and workbook (thousands of rows), with two title rows
# and an empty row above their headers, and all 25,000 accounts in the
# dictionary.
# Protects: every row comes through, every planted number is replaced, and
# the run finishes well within the CI time limit.
# A failure means big files lose rows, leak values or are impractically slow.
def test_large_files(tmp_path):
    rng = random.Random(SEED + 1)
    corpus = build_corpus(tmp_path, SEED + 1)
    planted, accounts = set(), set(corpus.accounts)
    with open(corpus.inputs / "big.csv", "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerows([["First Example Bank"], ["Export of 2026-01-15"], []])
        writer.writerow(["Account Number", "SSN", "Phone"])
        for _ in range(20000):
            acct, ssn = _digits(rng, 10), _ssn(rng)
            planted.update([acct, ssn])
            accounts.add(acct)
            writer.writerow([acct, ssn, f"({rng.randint(201, 989)}) 555-{rng.randint(1000, 9999)}"])
    workbook = openpyxl.Workbook()
    for row in (["First Example Bank"], ["Export of 2026-01-15"], [], ["Account", "SSN"]):
        workbook.active.append(row)
    for _ in range(5000):
        acct, ssn = _digits(rng, 11), _ssn(rng)
        planted.update([acct, ssn])
        accounts.add(acct)
        workbook.active.append([acct, ssn])
    workbook.save(corpus.inputs / "big.xlsx")
    write_dictionary(tmp_path / "accounts.xlsx", with_ids(accounts))

    done = run_cli(corpus, "in", "--quiet")
    assert done.returncode == 0, done.stdout[-2000:] + done.stderr
    with open(corpus.out / "big.csv", newline="", encoding="utf-8") as handle:
        assert len(list(csv.reader(handle))) == 20004
    for name in ("big.csv", "big.xlsx"):
        assert leaks(everything_in(corpus.out / name), planted) == [], name


# Scenario: two people start a run at the same moment, against the same
# dictionary, each with 3,000 of its account numbers.
# Protects: runs only read the dictionary, so both finish and publish, and it
# is unchanged. Every ID in every published file means, in the dictionary, the
# number it replaced.
# A failure means two runs' files disagree about who an ID belongs to.
def test_two_runs_at_once_never_disagree(tmp_path):
    corpus = build_corpus(tmp_path)
    numbers = {}
    for name, base in (("a", 11000000), ("b", 22000000)):
        folder = tmp_path / name
        folder.mkdir()
        numbers[name] = [str(base + i) for i in range(3000)]
        (folder / f"{name}.csv").write_text(
            "Account Number\n" + "\n".join(numbers[name]) + "\n", encoding="utf-8")
    rows = with_ids(numbers["a"] + numbers["b"])
    write_dictionary(tmp_path / "accounts.xlsx", rows)
    before = (tmp_path / "accounts.xlsx").read_bytes()
    command = [sys.executable, "-m", "scrubber", "--settings", str(tmp_path / "settings.ini"), "--quiet"]
    runs = {name: subprocess.Popen(command + [str(tmp_path / name), "--out", str(tmp_path / f"out_{name}")],
                                   cwd=tmp_path, env=offline_env(tmp_path), stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT, text=True, encoding="utf-8")
            for name in ("a", "b")}
    for name, run in runs.items():
        output, _ = run.communicate(timeout=600)
        assert run.returncode == 0, output

    assert (tmp_path / "accounts.xlsx").read_bytes() == before
    meaning = {ident: number for number, ident in rows}
    for name in runs:
        lines = (tmp_path / f"out_{name}" / f"{name}.csv").read_text(encoding="utf-8").splitlines()[1:]
        assert [meaning[i] for i in lines] == numbers[name]


# Scenario: the realistic folder again, with only the sample dictionary, so
# most accounts in it are not listed there; then the outputs once more. In
# both account modes.
# Protects: the promise of the tool: every unlisted account stays readable in
# the copies, is in the report as a likely one, masked, and in the Excel list
# in full; every SSN and
# dictionary account is gone; the exit code is 3; the dictionary isn't
# touched; no full number is on screen; scrubbing twice changes nothing.
# A failure means an account is left readable without a word, or a number
# nobody approved is replaced.
@pytest.mark.parametrize("mode", ["dictionary", "last3"])
def test_unlisted_accounts_are_listed_not_replaced(corpus, mode):
    dictionary = write_dictionary(corpus.root / "accounts.xlsx", SAMPLE_ROWS)
    before = dictionary.read_bytes()
    done = run_cli(corpus, "in", "--report", "report.csv", "--mode", mode)
    assert done.returncode == 3, done.stdout + done.stderr
    assert "STILL READABLE" in done.stdout
    assert leaks(done.stdout + done.stderr, corpus.sensitive) == []

    replaced = corpus.sensitive - corpus.accounts
    text = ""
    for path in corpus.out.iterdir():
        text += everything_in(path)
        assert leaks(everything_in(path), replaced) == [], path.name
    assert leaks(text, corpus.accounts) == sorted(corpus.accounts)

    with open(corpus.root / "report.csv", newline="", encoding="utf-8-sig") as handle:
        report = list(csv.reader(handle))
    listed = {row[3] for row in report if row[2] == "suspected account"}
    assert listed == {mask_account(number) for number in corpus.accounts}
    assert dictionary.read_bytes() == before
    assert sorted(p.name for p in corpus.root.glob("*accounts*")) == [
        "accounts.suspected.xlsx", "accounts.xlsx"]  # no backup, no lock
    excel = openpyxl.load_workbook(corpus.root / "accounts.suspected.xlsx")["Suspected"]
    assert {row[0] for row in excel.values if row[3] == "suspected account"} == corpus.accounts

    again = run_cli(corpus, "out", "--out", "out2", "--mode", mode)
    assert again.returncode == 3 and "-> " not in again.stdout
    for path in corpus.out.iterdir():
        assert content_of(path) == content_of(corpus.root / "out2" / path.name), path.name


# ------------------------------------------------------------- the page
# Starts the page exactly as `python -m scrubber.ui` does (runpy is what -m
# uses), after making the interrupt raise KeyboardInterrupt like Ctrl+C:
# on Windows for Ctrl+Break; elsewhere for SIGINT, which a child would
# otherwise ignore if the tests themselves run in the background.
START_PAGE = ("import runpy, signal\n"
              "signal.signal(getattr(signal, 'SIGBREAK', signal.SIGINT), signal.default_int_handler)\n"
              "runpy.run_module('scrubber.ui', run_name='__main__', alter_sys=True)\n")


class Page:
    """The real page server (`python -m scrubber.ui`, started through START_PAGE), plus the requests its script sends."""

    def __init__(self, corpus: Corpus, start=("-c", START_PAGE), flags=None):
        """Start the server and wait for its address.

        start  Python's arguments that start the page (test_browser.py uses
               plain "-m scrubber.ui" on Windows to try a real Ctrl+C)
        flags  Windows process flags; None gives it its own process group,
               so an interrupt won't reach pytest
        """
        if flags is None:
            flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        self.process = subprocess.Popen(
            [sys.executable, *start, "--no-browser",
             "--settings", str(corpus.root / "settings.ini")],
            cwd=corpus.root, env=offline_env(corpus.root), stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, text=True, encoding="utf-8",
            creationflags=flags)
        self.lines = queue.Queue()
        threading.Thread(target=self._read, daemon=True).start()
        self.url = self._wait_for("Scrubber page: ").split("Scrubber page: ", 1)[1].strip()
        parts = urllib.parse.urlsplit(self.url)
        self.host, self.port = parts.hostname, parts.port
        self.token = urllib.parse.parse_qs(parts.query)["t"][0]

    def _read(self):
        """Copy the server's output lines into a queue (never blocks the test)."""
        for line in self.process.stdout:
            self.lines.put(line)
        self.lines.put(None)

    def _wait_for(self, text: str, timeout: float = 60) -> str:
        """Return the first output line containing text."""
        while True:
            line = self.lines.get(timeout=timeout)
            assert line is not None, "the page stopped before printing " + text
            if text in line:
                return line

    def request(self, method: str, path: str, body: bytes = b"", token=None, origin=True,
                host=None):
        """Send one request the way the page's script does; return (status, bytes)."""
        connection = http.client.HTTPConnection(self.host, self.port, timeout=120)
        headers = {"Host": host or f"{self.host}:{self.port}",
                   "X-Scrubber-Token": self.token if token is None else token}
        if method == "POST":
            headers["Content-Length"] = str(len(body))
            if origin:
                headers["Origin"] = f"http://{self.host}:{self.port}"
        connection.request(method, path, body=body, headers=headers)
        response = connection.getresponse()
        data = response.read()
        connection.close()
        return response.status, data

    def post_json(self, path: str, data: dict):
        """POST a JSON body; return (status, decoded JSON)."""
        status, body = self.request("POST", path, json.dumps(data).encode())
        return status, json.loads(body)

    def interrupt(self) -> None:
        """Interrupt the server like Ctrl+C in its terminal (Ctrl+Break on Windows)."""
        self.process.send_signal(getattr(signal, "CTRL_BREAK_EVENT", signal.SIGINT))

    def stop(self):
        """Make sure the server process is gone."""
        if self.process.poll() is None:
            self.process.kill()
            self.process.wait(timeout=30)


@pytest.fixture
def page(corpus):
    """The real page server for this test's corpus; killed afterwards if still running."""
    server = Page(corpus)
    yield server
    server.stop()


def _scrub_through_page(page: Page, files, mode="dictionary"):
    """Clear, upload every file, run; return the run's JSON."""
    status, batch = page.post_json("/api/clear", {})
    assert status == 200
    for path in files:
        name = urllib.parse.quote(path.name)
        status, body = page.request("POST", f"/api/upload?name={name}&batch={batch['batch']}",
                                    path.read_bytes())
        assert status == 200, body
    status, result = page.post_json("/api/run", {"batch": batch["batch"], "mode": mode,
                                                  "show_originals": False})
    assert status == 200, result
    return result


# Scenario: a whole session on the real page server: open the page, upload
# one file of each type, scrub, download every result, run again,
# interrupt it (Ctrl+C).
# Protects: the page gives the same scrubbed files the command line saves;
# downloads hold no planted value; results show masked numbers only; old
# download links stop working after a newer run; the interrupt stops the
# process cleanly and leaves no uploaded copies or staging folders behind.
# A failure means the page loses, leaks or keeps sensitive data.
def test_page_session_end_to_end(corpus, page):
    status, html = page.request("GET", f"/?t={page.token}", token="")
    assert status == 200 and b"<html" in html.lower()
    status, settings = page.request("GET", "/api/settings")
    assert status == 200 and "accounts.xlsx" in settings.decode()

    files = sorted(p for p in corpus.inputs.iterdir() if p.is_file())
    result = _scrub_through_page(page, files)
    assert result["exit_code"] == 0
    assert [f["status"] for f in result["files"]] == ["ok"] * len(files)
    assert leaks(json.dumps(result), corpus.sensitive) == []
    assert result["suspects"]["unsure"]["total"]  # the order numbers are listed
    assert result["readable_note"]

    downloads = corpus.root / "downloaded"
    downloads.mkdir()
    for n, entry in enumerate(result["files"]):
        status, body = page.request("GET", f"/api/download/{result['run']}/{entry['download']}")
        assert status == 200
        saved = downloads / f"{n}{Path(entry['name']).suffix}"
        saved.write_bytes(body)
        assert leaks(everything_in(saved), corpus.sensitive) == [], entry["name"]
    # The downloads are exactly the files saved in the output folder.
    assert sorted(digest(downloads).values()) == sorted(digest(corpus.out).values())
    assert not list((corpus.root / "tmp").glob("document-scrubber-uploads-*/*.*"))

    first_run = result["run"]
    second = _scrub_through_page(page, [corpus.inputs / "clients.csv"], mode="last3")
    assert second["exit_code"] == 0 and "*" in json.dumps(second["files"][0]["replacements"])
    status, _ = page.request("GET", f"/api/download/{first_run}/0")
    assert status == 404

    page.interrupt()
    assert page.process.wait(timeout=60) == 0
    output = "".join(iter(lambda: page.lines.get(timeout=5), None))
    assert "Scrubber page stopped." in output
    assert leaks(output, corpus.sensitive) == []
    assert not list((corpus.root / "tmp").iterdir())
    assert not list(corpus.out.glob(".scrubbing-*"))


# Scenario: requests to the real page server without the right secret,
# address or origin.
# Protects: only the page itself, on this computer, with this session's
# secret, can use the server.
# A failure means another website or program could drive the scrubber.
def test_page_refuses_outsiders(corpus, page):
    assert page.request("GET", "/api/settings", token="")[0] == 403
    assert page.request("GET", "/api/settings", token=page.token[:-1] + "x")[0] == 403
    assert page.request("GET", "/api/settings", host=f"evil.example:{page.port}")[0] == 403
    assert page.request("POST", "/api/clear", b"{}", origin=False)[0] == 403
    status, _ = page.request("POST", "/api/run", b"{}", token="")
    assert status == 403 and page.process.poll() is None


# Scenario: an SSN column that lost its leading zeros, in a CSV, a workbook, a
# Word table and a PDF table, with one number that can't be an SSN.
# Protects: in every format the SSN is replaced and the other one is listed as a
# possible SSN with no ID, and the run ends with exit code 3.
# A failure means an SSN stays readable with nobody the wiser.
def test_ssn_column_without_zeros_in_every_format(make_settings, tmp_path):
    rows = [("Name", "SSN", "City"), ("Ann", "78051120", "Rome"), ("Bob", "12003456", "Oslo")]
    folder = tmp_path / "in"
    folder.mkdir()
    (folder / "a.csv").write_text("".join(",".join(row) + "\n" for row in rows))
    workbook = openpyxl.Workbook()
    for row in rows:
        workbook.active.append([int(v) if v.isdigit() else v for v in row])
    workbook.save(folder / "b.xlsx")
    document = docx.Document()
    table = document.add_table(rows=3, cols=3)
    for cells, row in zip(table.rows, rows):
        for cell, value in zip(cells.cells, row):
            cell.text = value
    document.save(str(folder / "c.docx"))
    pdf = pymupdf.open()
    page = pdf.new_page()
    for y, row in enumerate(rows):
        for x, value in enumerate(row):
            page.insert_text((60 + 150 * x, 80 + 30 * y), value)
    pdf.save(folder / "d.pdf")
    settings = make_settings()
    result = run_scrub([folder], settings)
    assert [(r.error, len(r.result.replacements)) for r in result.reports] == [(None, 1)] * 4
    assert [(s.reason, s.suggested_id, s.count) for s in result.suspects] == [("ssn_label", "", 4)]
    assert result.exit_code == EXIT_STILL_READABLE
    for path in settings.output_folder.iterdir():
        assert "78051120" not in everything_in(path), path.name


# Scenario: dates, phones and new accounts, as text and as numbers, under
# headings that name more than the SSN, in a CSV, a workbook, a Word table, a PDF
# table and a PDF form field.
# Protects: every format uses the same rule: none is replaced, and every one is
# listed with no ID.
# A failure means a date, a phone or a new account is replaced as an SSN.
def test_mixed_ssn_headings_in_every_format(make_settings, tmp_path):
    rows = [("Name", "SSN Verified Date", "SSN / Phone", "Account or SSN"),
            ("Ann", "11152024", "5551234", "87654321")]
    folder = tmp_path / "in"
    folder.mkdir()
    (folder / "a.csv").write_text("".join(",".join(row) + "\n" for row in rows))
    workbook = openpyxl.Workbook()
    for row in (rows[0], rows[1], [int(v) if v.isdigit() else v for v in rows[1]]):
        workbook.active.append(row)
    workbook.save(folder / "b.xlsx")
    document = docx.Document()
    table = document.add_table(rows=2, cols=4)
    for cells, row in zip(table.rows, rows):
        for cell, value in zip(cells.cells, row):
            cell.text = value
    document.save(str(folder / "c.docx"))
    pdf = pymupdf.open()
    page = pdf.new_page()
    for y, (name, value) in enumerate(zip(rows[0][1:], rows[1][1:])):
        widget = pymupdf.Widget()
        widget.field_name, widget.field_value = name, value
        widget.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
        widget.rect = pymupdf.Rect(40, 200 + 40 * y, 240, 220 + 40 * y)
        page.add_widget(widget)
    pdf.save(folder / "d.pdf")
    # A heading on a PDF page must name the number itself, so this table's
    # headings don't count at all: its numbers are listed for other reasons.
    pdf = pymupdf.open()
    page = pdf.new_page()
    for y, row in enumerate(rows):
        for x, value in enumerate(row):
            page.insert_text((40 + 140 * x, 80 + 30 * y), value)
    pdf.save(tmp_path / "table.pdf")
    table = run_scrub([tmp_path / "table.pdf"], make_settings())
    assert table.reports[0].result.replacements == []
    assert {s.number for s in table.suspects} == set(rows[1][1:])
    result = run_scrub([folder], make_settings())
    assert [(r.error, r.result.replacements) for r in result.reports] == [(None, [])] * 4
    assert {s.number for s in result.suspects} == set(rows[1][1:])
    assert {(s.reason, s.suggested_id) for s in result.suspects} == {("ssn_label", "")}
    assert result.exit_code == EXIT_STILL_READABLE


# Scenario: one number, in several layouts, in the places every format has:
# cells as text and as a number, a sentence, a Word number split over runs, a
# workbook inside a Word file, a PDF table and sentence, a file name.
# It is confirmed as an SSN.
# Protects: before that it is listed and readable; afterwards it is gone from
# every file and name, a phone and an amount stay, and scrubbing the copies
# again changes nothing.
# A failure means an SSN the person approved is still in one of the formats.
@pytest.mark.parametrize("mode", ["dictionary", "last3"])
def test_confirmed_ssn_in_every_format(make_settings, tmp_path, mode):
    forms = ("234567890", "234 56 7890", "234.56.7890", "23456-7890", "234-56-7890")
    kept = ("(555) 123-4567", "$234,567.89")
    folder = tmp_path / "in"
    folder.mkdir()
    (folder / "ref 234567890.csv").write_text("Note\n" + "".join(f"phone {f} x\n" for f in forms)
                                              + "".join(f'"{k}"\n' for k in kept))
    workbook = openpyxl.Workbook()
    for value in (234567890, *forms, *kept):
        workbook.active.append([value])
    workbook.save(folder / "b.xlsx")
    document = docx.Document()
    paragraph = document.add_paragraph("Number ")
    for part in ("234", "56", "7890"):
        paragraph.add_run(part)
    document.add_paragraph(" and ".join(kept))
    document.add_table(rows=1, cols=1).rows[0].cells[0].text = forms[3]
    document.save(str(folder / "c.docx"))
    _add_parts(folder / "c.docx", {"word/embeddings/Sheet1.xlsx": (folder / "b.xlsx").read_bytes()})
    pdf = pymupdf.open()
    sheet = pdf.new_page()
    draw_table(sheet, [("Name", "Contact"), ("Ann", forms[0]), ("Bob", kept[0])], (60, 200))
    sheet.insert_text((60, 300), f"Paid {kept[1]}, ref {forms[3]}.")
    pdf.save(folder / "d.pdf")
    pdf.close()

    def text_of(output):
        """Everything in a copy, with a Word file's runs joined and its workbook opened."""
        texts = [output.name, everything_in(output)]
        if output.suffix == ".docx":
            made = docx.Document(str(output))
            texts += [p.text for p in made.paragraphs]
            with zipfile.ZipFile(output) as archive:
                inner = tmp_path / "inner.xlsx"
                inner.write_bytes(archive.read("word/embeddings/Sheet1.xlsx"))
            texts.append(everything_in(inner))
        return "\n".join(texts)

    before = run_scrub([folder], make_settings(mode=mode, output_folder=tmp_path / "before"))
    assert "234567890" in {suspect.ssn for suspect in before.suspects}
    for output in before.outputs:
        assert leaks(text_of(output), forms), output.name

    settings = make_settings(mode=mode)
    result = run_scrub([folder], settings, confirmed_ssns={"234567890"})
    assert [r.error for r in result.reports] == [None] * 4
    for output in result.outputs:
        text = text_of(output)
        assert leaks(text, forms) == [], output.name
        assert all(k in text for k in kept), output.name
    assert "ref XXX-XX-XXXX.csv" in [output.name for output in result.outputs]
    again = run_scrub([settings.output_folder], make_settings(mode=mode, output_folder=tmp_path / "again"),
                      confirmed_ssns={"234567890"})
    assert [r.result.replacements for r in again.reports] == [[]] * 4


# Scenario: on the real page server, with the network blocked: scrub a file,
# approve an account and an SSN, deny a third number, scrub again, stop.
# Protects: the whole job works in the real program; the copy and the
# dictionary are right; no answer and nothing in the terminal holds a full
# number; no uploaded copy is left behind.
# A failure means approving on the page only works in the tests, or leaks.
def test_confirm_through_the_page(corpus, page):
    source = corpus.root / "listed.csv"
    source.write_text("Note\nAccount 87654321\n234567890\nref 99887766\n")
    numbers = ["87654321", "234-56-7890", "99887766"]
    first = _scrub_through_page(page, [source])
    picks = {name: [i["pick"] for i in group["items"]] for name, group in first["suspects"].items()}

    batch = page.post_json("/api/clear", {})[1]["batch"]
    page.request("POST", f"/api/upload?name=listed.csv&batch={batch}", source.read_bytes())
    status, second = page.post_json("/api/confirm", {
        "batch": batch, "run": first["run"], "accounts": picks["likely"],
        "ssns": picks["possible_ssn"], "denied": picks["unsure"]})
    assert status == 200
    [added] = second["confirmed"]["accounts"]
    assert (corpus.out / "listed.csv").read_text() == f"Note\nAccount {added['id']}\nXXX-XX-XXXX\nref 99887766\n"
    assert ("87654321", added["id"]) in read_dictionary(corpus.root / "accounts.xlsx")
    assert len(second["denied"]) == 1 and leaks(json.dumps([first, second]), numbers) == []

    page.interrupt()
    assert page.process.wait(timeout=60) == 0
    assert leaks("".join(iter(lambda: page.lines.get(timeout=5), None)), numbers) == []
    assert not list((corpus.root / "tmp").iterdir())


# Scenario: on the real page server, with the network blocked: add an account
# to the dictionary, scrub a file (ID in the copy), remove the account, scrub
# (readable and listed), undo, scrub (same ID), interrupt.
# Protects: the page's dictionary API changes what the scrubber replaces;
# the remove and undo are consistent; no server answer or terminal line
# holds the full account number.
# A failure means adding or removing an account from the page has no effect
# on what the scrubber does, or a full number leaks into a response or the log.
def test_dictionary_through_the_page(corpus, page):
    new_number = "55566677890"
    csv_path = corpus.inputs / "new_account.csv"
    csv_path.write_text(f"Account Number\n{new_number}\n", encoding="utf-8")

    # Get the current version and add the new account to the dictionary.
    status, listed = page.post_json("/api/dictionary/list", {"search": "", "show_originals": False})
    assert status == 200
    version = listed["version"]
    next_id = listed["next_id"]

    status, added = page.post_json("/api/dictionary/add", {"version": version, "number": new_number})
    assert status == 200 and added["id"] == next_id
    assert leaks(json.dumps(added), {new_number}) == []

    # Scrub: the account is in the dictionary, so its ID appears in the copy.
    result1 = _scrub_through_page(page, [csv_path])
    assert result1["exit_code"] == 0
    assert leaks(json.dumps(result1), {new_number}) == []
    output1 = (corpus.out / "new_account.csv").read_text(encoding="utf-8")
    assert next_id in output1 and new_number not in output1

    # Remove the account (found by its ID in the masked list).
    status, listed2 = page.post_json("/api/dictionary/list", {"search": "", "show_originals": False})
    assert status == 200
    entry = next(e for e in listed2["entries"] if e["id"] == next_id)
    status, removed = page.post_json(
        "/api/dictionary/remove", {"version": listed2["version"], "row": entry["row"]})
    assert status == 200
    assert leaks(json.dumps(removed), {new_number}) == []
    undo_token = removed["undo"]

    # Scrub: account not in dictionary; file stays readable and is listed.
    result2 = _scrub_through_page(page, [csv_path])
    assert result2["exit_code"] == EXIT_STILL_READABLE
    assert leaks(json.dumps(result2), {new_number}) == []
    assert new_number in (corpus.out / "new_account.csv").read_text(encoding="utf-8")

    # Undo: the account is restored and gets the same ID.
    status, undone = page.post_json("/api/dictionary/undo", {"undo": undo_token})
    assert status == 200 and undone["id"] == next_id

    # Scrub: the account has its old ID back in the output.
    result3 = _scrub_through_page(page, [csv_path])
    assert result3["exit_code"] == 0
    assert leaks(json.dumps(result3), {new_number}) == []
    output3 = (corpus.out / "new_account.csv").read_text(encoding="utf-8")
    assert next_id in output3 and new_number not in output3

    # Interrupt; the terminal log holds no full number.
    page.interrupt()
    assert page.process.wait(timeout=60) == 0
    output = "".join(iter(lambda: page.lines.get(timeout=5), None))
    assert leaks(output, {new_number}) == []
    assert not list((corpus.root / "tmp").iterdir())
