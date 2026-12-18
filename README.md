# document_scrubber

Removes **Social Security numbers** and **account numbers** from CSV, Excel,
Word and PDF files. It runs entirely on your own computer and never connects
to the internet. Your original files are never changed; scrubbed copies go to
an output folder.

- SSNs become `XXX-XX-XXXX`.
- Account numbers become their ID from your Excel dictionary (`ACC001`).
  New account numbers get the next ID, which is added to the dictionary. You
  can choose to keep only the last 3 digits (`*****789`) instead.
- Every change is listed on screen, with the original numbers masked.

## Contents

- [Setup (once)](#setup-once)
- [Running it](#running-it)
- [Google Sheets and Google Docs](#google-sheets-and-google-docs)
- [What gets scrubbed](#what-gets-scrubbed)
- [The account dictionary](#the-account-dictionary)
- [Settings](#settings)
- [The report](#the-report)
- [Supported files and limits](#supported-files-and-limits)
- [Running the tests](#running-the-tests)
- [How the code is organised](#how-the-code-is-organised)

## Setup (once)

Needs Python 3.9 or newer. Installing the libraries is the only step that
needs an internet connection.

```bash
cd document_scrubber
python3 -m venv .venv
source .venv/bin/activate
pip install --require-hashes -r requirements.txt
```

Every library is pinned to an exact version and its published checksum, so
pip refuses a download that was tampered with.

## Running it

```bash
source .venv/bin/activate
python -m scrubber path/to/folder
```

You can pass files, folders, or several of each. Folders are searched
including sub-folders, and the scrubbed copies keep the same sub-folder
layout in the output folder. SSNs and account numbers in file and folder
names are scrubbed too (`Bob 234-56-7890.csv` becomes
`Bob XXX-XX-XXXX.csv`).

The tool refuses to start, and changes nothing, if an output file or the
`--report` file would land on an input file, the dictionary (or its
backups) or the settings file.

| Option | What it does |
|---|---|
| `--out FOLDER` | Output folder (default from settings: `data/scrubbed`) |
| `--dictionary FILE` | Account dictionary to use for this run |
| `--mode dictionary` / `--mode last3` | Replace account numbers with dictionary IDs, or keep the last 3 digits |
| `--settings FILE` | Use a different settings file |
| `--report FILE.csv` | Also save the report as a CSV file |
| `--show-originals` / `--no-show-originals` | Show full original numbers in the report, or mask them even if settings.ini says to show them |
| `--quiet` | Print only failures and the summary |

Exit codes: `0` everything scrubbed, `1` some files failed (the rest were
scrubbed) or the `--report` file couldn't be written, `2` nothing was done
(bad settings, dictionary or paths).

File and folder names are scrubbed too, including numbers joined to words
with `_` or `-` (`John_123-45-6789.csv` becomes `John_XXX-XX-XXXX.csv`). When
two names become the same after scrubbing, the later ones get ` (2)`, ` (3)`.

## Google Sheets and Google Docs

The scrubber works offline, so it can't open files inside Google Drive.
Download them first, then scrub the downloaded file:

- **Google Sheets:** File → Download → **Microsoft Excel (.xlsx)** (or
  **Comma-separated values (.csv)** for one sheet).
- **Google Docs:** File → Download → **Microsoft Word (.docx)**.

## What gets scrubbed

**SSNs**
- Written as `123-45-6789` or `123 45 6789`: always. Look-alike characters
  Word and PDFs use (non-breaking hyphens and spaces, en dashes) count too.
- Written as 9 digits in a row (`123456789`): when a word like "SSN" or
  "Social Security" is just before it, or it's in a column headed "SSN".
- Numbers that can't be real SSNs (starting 000, 666 or 9, or with an all-zero
  group) are left alone.

**Account numbers**
- Any number already in your dictionary, written with at least 6 digits
  (`000012345`, `0000-12345`): always, wherever it appears.
- A dictionary number written shorter (`12345`, because leading zeros were
  dropped): only with account context, like a new number below. This stops
  ZIP codes and quantities that happen to equal a short entry being replaced.
- A new 6–17 digit number (dashes allowed, or groups of 4 separated by
  spaces): when a word like "account", "acct", "a/c" or "routing" is just
  before it, when it follows another account number in a list
  (`Accounts: 12345678, 23456789`), or when it's in a column whose header
  mentions an account.
- Not when an exclude word sits between the keyword and the number
  (`Account holder phone: 5551234567`).

**Left alone:** phone numbers, dates, money amounts (`$12345678`,
`1,234,567.89`), and numbers with no account word nearby.

## The account dictionary

An Excel file whose first sheet has these two columns in row 1 (any order,
other columns are ignored):

| Account Number | Account ID |
|---|---|
| 000012345 | ACC001 |
| 000023456 | ACC002 |
| 000034567 | ACC003 |

- **Matching ignores leading zeros, dashes and spaces**, because Excel often
  turns `000012345` into `12345`. This means `12345` and `0012345` count as
  the same account.
- **New numbers** get the next ID in the same pattern (`ACC004`) and are added
  as new rows at the bottom, stored as text so their leading zeros stay.
  Existing rows are never changed.
- The same new number found in several files gets **one** ID. Every file
  is read once before any is written, so once a number is labelled as an
  account anywhere, every copy of it in every file is replaced, even
  unlabelled copies in files read earlier.
- Before adding rows, a dated **backup** is saved next to the file
  (`accounts.backup-20261213-153000.xlsx`).
- The dictionary is written **once, at the end**. Scrubbed files are only
  placed in the output folder after it's saved, so the two always agree. If
  the run is interrupted, nothing is written at all.
- **Close the dictionary in Excel** before running; the tool stops if Excel
  has it open.
- If the file has a problem (missing columns, one number with two IDs, one ID
  for two numbers, a row with only a number or only an ID), the tool stops
  and names the rows before changing anything.

## Settings

`settings.ini` holds the defaults. The first run creates it from
[settings.example.ini](settings.example.ini); edit `settings.ini`, not the
example. Every line is commented. Relative paths are read from the folder the
settings file is in. Command-line options override the file for one run.

`settings.ini` and the `data/` folder are in `.gitignore`, so your paths and
real files never go into git.

| Section | Setting | Default | Meaning |
|---|---|---|---|
| `[paths]` | `dictionary` | `data/accounts.xlsx` | Account dictionary |
| | `output_folder` | `data/scrubbed` | Where scrubbed copies go |
| `[accounts]` | `mode` | `dictionary` | `dictionary` or `last3` |
| | `keywords` | `account, acct, a/c, routing` | Words marking an account number |
| | `exclude_keywords` | `phone, tel, fax, zip, date, amount, invoice` | Words that cancel a keyword |
| | `min_digits` / `max_digits` | `6` / `17` | Length range for new account numbers |
| | `new_id_prefix` / `new_id_digits` | `ACC` / `3` | ID format, only for an empty dictionary |
| | `backup_dictionary` | `yes` | Back up before adding rows |
| `[ssn]` | `replacement` | `XXX-XX-XXXX` | Replacement text (no digits allowed) |
| | `keywords` | `ssn, social security, ss#, ss no` | Words marking a plain 9-digit SSN |
| `[report]` | `show_originals` | `no` | Show full originals in the report |

A misspelled setting or bad value stops the run and names the setting.

## The report

```
Scrubbing 3 files with settings.ini (dictionary: data/accounts.xlsx)

statements.xlsx
  Sheet1!B4  account  ******345   -> ACC001
  Sheet2!C9  account  *****891    -> ACC004  (new, added to dictionary)
  Sheet1!E4  SSN      ***-**-6789 -> XXX-XX-XXXX

letter.docx
  body, paragraph 3             SSN      ***-**-1120 -> XXX-XX-XXXX
  body, table 1, row 2, cell 2  account  ******345   -> ACC001

notes.pdf   SKIPPED: image-only PDF (needs OCR)

Summary: 2 scrubbed, 1 skipped | 2 SSNs, 3 account numbers (1 new ID added)
Dictionary: 1 new row added to data/accounts.xlsx (backup: accounts.backup-20261213-153000.xlsx)
Output: data/scrubbed
```

Originals are masked: SSNs show the last 4 digits, account numbers the last 3.
`--show-originals` prints them in full (with a warning line). Remember that
your terminal and any saved report keep what's printed.

## Supported files and limits

| Type | What is scrubbed | Notes |
|---|---|---|
| `.csv` | Every cell | Encoding (UTF-8, Windows/Latin-1, UTF-16/32 with a byte-order mark), delimiter and line endings kept. Quoting may be tidied. Files with NUL bytes and no byte-order mark are refused. |
| `.xlsx` | Every cell on every sheet, numbers stored as numbers, formulas, cell comments, hyperlinks, sheet names, page headers/footers, data-validation lists, defined names, workbook properties | Formatting kept. A changed formula or renamed sheet gets a warning to check it. The saved file is re-checked part by part and deleted if anything is still readable. Charts may not survive (an openpyxl limit). |
| `.docx` | Body, tables, text boxes, headers, footers, footnotes, endnotes, comments, tracked changes (old and new text), field codes, form-field defaults, hyperlink targets, picture alt text, document properties, content-control data, charts, SmartArt, embedded Excel/Word files | Numbers split across bold/plain text, tabs or line breaks are caught. Formatting kept. The page-1 thumbnail picture Word saves is removed, since it shows the original text. The saved file is re-checked part by part and deleted if anything is still readable. |
| `.pdf` | Page text, form field names and values, comments (text, author, subject), link addresses, bookmarks, document properties, XMP metadata | **True redaction**: the original text is removed, not covered. The saved file is re-read: if any replaced value or any SSN-shaped number is still readable, it is deleted and the file is reported as failed. Pictures and attached files can't be checked; warnings name them. |

Not handled:
- **Scanned PDFs** (pictures of pages) need OCR. A PDF with no text at all is
  skipped and not copied. In other PDFs, every page holding pictures is named
  in a warning, and so are files attached inside the PDF.
- Password-protected PDFs, old `.xls` and `.doc` files, and images.
- Pictures, embedded objects other than Excel/Word files, and other
  unrecognised parts: a warning names them, and if such a part visibly holds
  an SSN or account number the whole file fails instead.
- Word files containing an embedded HTML/RTF chunk (shown by Word as body
  text, but often encoded): the file fails, since the chunk can't be checked
  reliably. Open it in Word and save it again to turn the chunk into normal
  text, then scrub it.

PyMuPDF (used for PDFs) is AGPL-licensed, which is fine for internal use.

## Running the tests

```bash
pip install --require-hashes -r requirements-dev.txt
python -m pytest
```

The suite blocks all network access while it runs, builds every sample file
itself (no real data is committed), and fails if line+branch coverage drops
below 90%.

GitHub runs the same suite on every pull request (and on pushes to dev and
main) on Windows, macOS and Linux with Python 3.9 and 3.12; the results
show as checks on the pull request. See `.github/workflows/tests.yml`.

## How the code is organised

```
scrubber/
  cli.py          command line: settings -> dictionary -> handlers -> report
  settings.py     reads and checks settings.ini
  detectors.py    finds SSNs and account numbers in text
  dictionary.py   the Excel account dictionary (read, look up, add, save)
  scrub.py        decides each replacement and applies it to text
  report.py       the on-screen report and the CSV report
  safety.py       the post-save check every handler runs on its output
  handlers/       one file per document type (csv, excel, word, pdf),
                  plus office_zip.py shared by Word and Excel
tests/            one test file per module, plus end-to-end tests
```

Every file starts with a comment explaining where it sits and how data flows
through it, and every test says what it protects.
