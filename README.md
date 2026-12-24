# document_scrubber

Removes **Social Security numbers** and **account numbers** from CSV, Excel,
Word and PDF files. It runs entirely on your own computer and never connects
to the internet. Your original files are never changed; scrubbed copies go to
an output folder.

- SSNs become `XXX-XX-XXXX`.
- Account numbers become their ID from your Excel dictionary (`ACCT1`).
  New account numbers get the next ID, which is added to the dictionary. You
  can choose to keep only the last 3 digits (`*****789`) instead.
- Every change is listed on screen, with the original numbers masked.
- Long numbers it left alone are listed too, so you can check whether any is
  an account number nobody labelled.
- Use it from the command line, or from a simple page in your browser
  (`python -m scrubber.ui`) that works the same on Windows, macOS and Linux.

## Contents

- [Setup (once)](#setup-once)
- [Running it](#running-it)
- [Using the page in your browser](#using-the-page-in-your-browser)
- [Google Sheets and Google Docs](#google-sheets-and-google-docs)
- [What gets scrubbed](#what-gets-scrubbed)
- [The account dictionary](#the-account-dictionary)
- [Settings](#settings)
- [The report](#the-report)
- [Numbers to review](#numbers-to-review)
- [Supported files and limits](#supported-files-and-limits)
- [Running the tests](#running-the-tests)
- [How the code is organised](#how-the-code-is-organised)

## Setup (once)

Needs Python 3.12. Installing the libraries is the only step that
needs an internet connection.

```bash
cd document_scrubber
python3.12 -m venv .venv         # Windows: py -3.12 -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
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
(bad settings, dictionary or paths, or another run changed the dictionary
at the same time), `130` stopped with Ctrl+C.

Links (symlinks) inside a folder are not followed, so the files they point
to are not scrubbed and don't appear in the output. Pass such a file
directly if you need it scrubbed.

File and folder names are scrubbed too, including numbers joined to words
with `_` or `-` (`John_123-45-6789.csv` becomes `John_XXX-XX-XXXX.csv`). When
two names become the same after scrubbing, the later ones get ` (2)`, ` (3)`.

## Using the page in your browser

```bash
source .venv/bin/activate        # Windows: .venv\Scripts\activate
python -m scrubber.ui
```

Your browser opens a page where you can:

1. See the settings in use (dictionary, output folder), or change any
   setting on the **Settings** tab (see [Settings](#settings)).
2. Drop files onto the page, or click **Choose files**.
3. Choose this run's account-number mode and whether to show original numbers.
4. Click **Scrub**. Each file's results appear: replacements (masked), warnings,
   numbers to review, and a **Download scrubbed copy** link. The scrubbed
   copies are also saved in the output folder, exactly as the command line
   saves them, and new account numbers are added to the dictionary.
5. When you're done, press Ctrl+C in the terminal window you started it
   from. Closing the browser tab doesn't stop it.

Options: `--settings FILE` uses another settings file; `--no-browser` only
prints the address (open it yourself, for example in another browser).

**How it stays private.** The page is served by a small program on your own
computer, at `http://127.0.0.1:<port>/?t=<secret>`:

- It answers only this computer (127.0.0.1); other computers can't reach it.
- Every request must carry the secret in the address, which is made fresh
  each time the page starts. Requests without it, from another website, or
  using another address are refused.
- The page loads nothing from the internet, and your browser is told to
  block anything that tries.
- It works on uploaded copies: your original files are never touched. The
  copies sit in a private folder in your system's temp folder (never in the
  output folder, which you may sync or share) and are deleted after each
  run, when an upload fails, and when the page stops. While in use, work
  folders (these and a run's own `.scrubbing-*` folder in the output
  folder) are marked as alive every 30 seconds; a folder left by a crash
  (closing the window, a power cut) stops being refreshed and is deleted by
  the next run or page start once it is 5 minutes stale. If the page starts
  sooner, it names the folder and leaves it for the next time.
- Download links belong to the latest run: after a newer run (say in
  another tab), older links stop working instead of giving another run's
  file.
- Limits: 200 MB a file, 1 GB and 500 files a run. One run at a time.
- To pick files, browsers only allow choosing files, not folders. To scrub
  a whole folder tree, use the command line.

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
- In a list, a comma, `;`, `&`, "and" or "or" always joins the next number. With
  only a space or a new line between two numbers, the second counts only if
  the first was itself labelled or in a list, and never across the cells of
  one row in a PDF (a list down a column is fine). So in
  `Paid 12345678 77001122`, where only the first is in your dictionary, the
  second is listed for review.
- **In a PDF table**, a number alone in its cell counts as an account number or
  SSN when the first words straight above it, in a row of headings, name one
  ("Account Number", "Acct No", "SSN"). The match stops at a title, another
  heading or a wide blank space; anything unsure is left alone. A table that
  goes on over the next page without its headings printed again is one of
  those: its new account numbers are listed for review, not replaced.
- Not when an exclude word sits between the keyword and the number
  (`Account holder phone: 5551234567`).

**Account numbers with letters** (`AB1234567`, `12-AB-34567`)

Letters and digits together are often something else (an invoice, a product
code, a reference), so these are handled more carefully:
- Any one already in your dictionary, written with at least 6 letters and
  digits: always, wherever it appears. Case, dashes and spaces don't matter
  (`ab-1234567` and `AB 1234567` are `AB1234567`), but leading zeros do, and `AB1234567` is never
  the same account as `1234567`.
- A new one needs 6–17 letters and digits, at least 4 of them digits (so
  `SAVINGS2` or `COVID-19` never count), and is never an ID: one already in
  the dictionary (`ACC001`) or one shaped like a new one (`ACCT4`). Dates
  such as `15-Jan-2024` or `2024-01-15T10:30` never count either. Then the `[accounts] with_letters` setting decides:

| `with_letters` | In a column headed "Account Number", "Acct No" or "Account #" | After a word like "account" |
|---|---|---|
| `off` | left alone | left alone |
| `column` | replaced | left alone |
| `review` (default) | replaced | left alone, but listed under [Numbers to review](#numbers-to-review) |
| `keyword` | replaced | replaced |

  In a list (`Accounts: AB1234567, 12345678, CD7654321`), every value counts as
  being after the word: digits-only numbers are replaced, and ones with letters
  follow the table.

  One right after another account with only a space between, and no such word
  (`Paid AB1234567 CD7654321`), is listed for review under `review` and
  `keyword`, not replaced.

  Only a header naming the *number* counts: "Account ID", "Account Type" or
  "Account Holder" columns hold IDs, words and names, so letters in them are
  never taken for account numbers.

**Finding a table's header row** (CSV, Excel and Word tables)

A header row is a row of two or more short labels, at least one naming an
account or SSN, directly above rows with numbers in that column. Row 1 also
counts as the header, unless it is just a title: one cell alone above a wider
table, saying more than "Account Number" or "SSN". So title rows above the
table, as in many bank exports, don't hide its header.

- "Short label" means text with no number longer than a year.
- **Several tables in one sheet:** a new header takes over only after an empty
  row. A second table without an account column (say, orders) is left alone if
  the first header was below row 1; if it was in row 1, that header still
  applies to the whole sheet.
  The first header can still cover a second table that holds no accounts.
  Numbers under the old account column are then replaced and added to the
  dictionary. This happens when:
  - there is no empty row between the two tables;
  - after the empty row comes a total row with a number or formula in it, and
    the second table's headings directly below that;
  - the second table has a column headed "Account Closed" right where the
    account column was.

  After scrubbing a sheet with several tables, check the new rows in your
  dictionary.
- **Empty rows inside a titled table:** the header stays in force, unless the
  next row of two or more cells holds only labels. A row with a number, a
  formula, "n/a", "none" or "unknown" in it, or with "Account closed" in the
  account column, is not one. A row of ordinary words ("Eve / moved / ok") looks
  the same as labels, so it ends the header: new account numbers below it are
  only listed for you to check, and ones with letters are not listed. A note
  such as "Account frozen" there is taken for a new header, so ones with
  letters below it can be missed too.
- **Rows below the table** still count as part of it: a footer such as
  "Phone / 5551234567" under an account column is replaced and added to the
  dictionary.
- **Not recognised below a title:** a header spread over two lines, one with a
  full date in a label ("Balance 01/31/2026"), or one whose first row of data
  has no numbers at all. The same goes for a CSV that separates cells with
  semicolons, tabs or pipes but has commas in both its titles and its amounts.
  New account numbers there are not replaced: digits-only ones are listed for
  you to check, ones with letters are not (see
  [Numbers to review](#numbers-to-review)).

**Left alone:** phone numbers, dates, money amounts (`$12345678`,
`1,234,567.89`), and numbers with no account word nearby. Long ones of those
are listed for you to check (see [Numbers to review](#numbers-to-review)).

## The account dictionary

An Excel file whose first sheet has these two columns in row 1 (any order,
other columns are ignored):

| Account Number | Account ID |
|---|---|
| 000012345 | ACCT1 |
| 000023456 | ACCT2 |
| 000034567 | ACCT3 |

**Starting one:** copy [accounts.template.xlsx](accounts.template.xlsx) to
`data/accounts.xlsx` (or wherever `[paths] dictionary` points) and type in
the accounts you already know, one per row. Its Account Number column is
formatted as text so leading zeros stay, and its second sheet explains each
rule below. Left empty, it works too: every account found gets a new ID
from `ACCT1`.

```bash
mkdir -p data && cp -n accounts.template.xlsx data/accounts.xlsx
```

This creates the `data/` folder if needed and never overwrites a dictionary
that is already there (`-n`).

- **Matching ignores leading zeros, dashes and spaces**, because Excel often
  turns `000012345` into `12345`. This means `12345` and `0012345` count as
  the same account.
  Every other comparison works the same way. After `000123456` is replaced,
  the re-check of the saved file fails it if the same account is still
  readable written another way (`123456`, `0000123456`, `000-123456`; 6+
  digits). The review list shows one number written two ways in one place
  only once.
- **New numbers** always get an ID of `ACCT` plus a plain number with no
  leading zeros (`ACCT1`, `ACCT2` ... `ACCT10`), counting on from the highest
  `ACCT` number already in the file (`ACCT4` after `ACCT3`). Zero-padded
  `ACCT` IDs you typed count by their number (`ACCT0005` is 5). IDs in
  another format (`ACC001`, `CUST-7`) are kept as they are and don't affect
  the numbering. New numbers are added as new rows at the bottom, stored
  as text so their leading zeros stay. Existing rows are never changed.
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
- **Two runs at once** (two terminals, or the command line and the page) are
  safe: only one can save the dictionary. The other stops with "changed while
  the run was going" (exit code 2), writes no files, and can simply be run
  again. This uses a small hidden file next to the dictionary
  (`.accounts.xlsx.scrubber-lock`); leave it there.
- If the file has a problem (missing columns, one number with two IDs, one ID
  for two numbers, a row with only a number or only an ID, a note next to a
  number such as `12345678 (closed)`), the tool stops
  and names the rows before changing anything.

## Settings

`settings.ini` holds the defaults. The first run creates it from
[settings.example.ini](settings.example.ini); edit `settings.ini`, not the
example. Every line is commented. Relative paths are read from the folder the
settings file is in. Command-line options override the file for one run.

`settings.ini` and the `data/` folder are in `.gitignore`, so your paths and
real files never go into git.

**Changing settings on the page.** The browser page's **Settings** tab shows
every setting below with its default and a short explanation. **Save**
checks each value with the same rules as a run and writes only the lines
that changed into `settings.ini` (or the `--settings` file), so its comments
and layout stay. Only settings you changed on the page are saved, so edits
made to the file elsewhere while the tab is open are kept. A bad value is named next to its field and nothing is
saved. Saving is refused while a run is in progress; the next run, on the
page or the command line, uses the new values. If the file already has a
bad value (say, from a typo in a text editor), the tab still opens and shows
which setting to fix.

| Section | Setting | Default | Meaning |
|---|---|---|---|
| `[paths]` | `dictionary` | `data/accounts.xlsx` | Account dictionary |
| | `output_folder` | `data/scrubbed` | Where scrubbed copies go |
| `[accounts]` | `mode` | `dictionary` | `dictionary` or `last3` |
| | `keywords` | `account, acct, a/c, routing` | Words marking an account number |
| | `exclude_keywords` | `phone, tel, fax, zip, date, amount, invoice` | Words that cancel a keyword |
| | `min_digits` / `max_digits` | `6` / `17` | Length range for new account numbers |
| | `with_letters` | `review` | New account numbers with letters: `off`, `column`, `review` or `keyword` (see [What gets scrubbed](#what-gets-scrubbed)) |
| | `backup_dictionary` | `yes` | Back up before adding rows |
| `[ssn]` | `replacement` | `XXX-XX-XXXX` | Replacement text (no digits allowed) |
| | `keywords` | `ssn, social security, ss#, ss no` | Words marking a plain 9-digit SSN |
| `[report]` | `show_originals` | `no` | Show full originals in the report |
| | `review_numbers` | `yes` | List long numbers left unchanged, for review |

The old `new_id_prefix` and `new_id_digits` settings no longer do anything:
new IDs are always `ACCT1`, `ACCT2` and so on. A settings file that still
has them loads fine; their values are ignored.

A misspelled setting or bad value stops the run and names the setting.

## The report

```
Scrubbing 3 files with settings.ini (dictionary: data/accounts.xlsx)

statements.xlsx
  Sheet1!B4  account  ******345   -> ACCT1
  Sheet2!C9  account  *****891    -> ACCT4  (new, added to dictionary)
  Sheet1!E4  SSN      ***-**-6789 -> XXX-XX-XXXX

letter.docx
  body, paragraph 3             SSN      ***-**-1120 -> XXX-XX-XXXX
  body, table 1, row 2, cell 2  account  ******345   -> ACCT1

  Long numbers left unchanged (check whether any are account numbers):
    body, paragraph 7  *****432

notes.pdf   SKIPPED: image-only PDF (needs OCR)

Summary: 2 scrubbed, 1 skipped | 2 SSNs, 3 account numbers (1 new ID added) | 1 long number to review
Dictionary: 1 new row added to data/accounts.xlsx (backup: accounts.backup-20261213-153000.xlsx)
Output: data/scrubbed
```

Originals are masked: SSNs show the last 4 digits, account numbers the last 3.
`--show-originals` prints them in full (with a warning line). Remember that
your terminal and any saved report keep what's printed.

## Numbers to review

A new account number is only replaced when something marks it as one: a
keyword such as "account" just before it, an account column header (in a PDF,
the heading printed above it), or a list of account numbers (see [What gets scrubbed](#what-gets-scrubbed)). So
the report also lists every **long number it left unchanged**, per file, with
where it is:

- Listed: numbers with at least `min_digits` digits (6 by default), plain or
  with dashes or groups of 4 (`98765432`, `4455-667788`, `1234 5678 9012`).
- Not listed: numbers that were replaced; phone numbers (`555-123-4567`,
  `(555) 123-4567`, `+1 555 123 4567`); dates like `2024-01-15`; numbers
  right after an exclude word (phone, date, zip, amount, invoice, ...) or in a
  column whose header has one; money and decimals.
- In a PDF, a number laid out like a phone number or ZIP+4 (`555-123-4567`,
  `12345-6789`) under a heading such as "Account Number" is listed too, so you
  can decide.
- In dictionary mode every file is read before anything is written, so a
  number labelled in any file of the run is replaced everywhere and never
  listed.
- Masked like everything else (last 3 digits) unless you show originals.
- At most 200 per file, then "...and N more".
- In the `--report` CSV each one is a row of type `review`; on the page they
  appear under **Numbers to review**.

If one is an account number: add it to the dictionary, or add its label (for
example `ref` or `member id`) to `keywords` in `settings.ini`, then run again.
To turn the list off, set `review_numbers = no` in `[report]`.

## Supported files and limits

| Type | What is scrubbed | Notes |
|---|---|---|
| `.csv` | Every cell | Encoding (UTF-8, Windows/Latin-1, UTF-16/32 with a byte-order mark), delimiter and line endings kept. Quoting may be tidied. Files with NUL bytes and no byte-order mark are refused. |
| `.xlsx` | Every cell on every sheet, numbers stored as numbers, formulas, cell comments, hyperlinks, sheet names, page headers/footers, data-validation lists, defined names, workbook properties | Formatting kept. A changed formula or renamed sheet gets a warning to check it. The saved file is re-checked part by part and deleted if anything is still readable. Charts may not survive (an openpyxl limit). |
| `.docx` | Body, tables, text boxes, headers, footers, footnotes, endnotes, comments, tracked changes (old and new text), field codes, form-field defaults, hyperlink targets, picture alt text, document properties, content-control data, charts, SmartArt, embedded Excel/Word files | Numbers split across bold/plain text, tabs or line breaks are caught. Formatting kept. The page-1 thumbnail picture Word saves is removed, since it shows the original text. The saved file is re-checked part by part and deleted if anything is still readable. |
| `.pdf` | Page text (tables too: numbers are matched to the column heading above them), form field names and values, comments (text, author, subject), link addresses, bookmarks, document properties, XMP metadata | **True redaction**: the original text is removed, not covered. The saved file is re-read: if any replaced value or any SSN-shaped number is still readable, it is deleted and the file is reported as failed. Pictures and attached files can't be checked; warnings name them. |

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

The suite blocks all network access while it runs (only this computer's own
loopback address is allowed, for the page's tests), builds every sample file
itself (no real data is committed), and fails if line+branch coverage drops
below 90%.

`tests/test_end_to_end.py` runs the real programs (`python -m scrubber` and
`python -m scrubber.ui`) as separate processes over a realistic made-up set
of files of every type, with the network blocked inside those processes too
(`tests/offline_guard/`). It checks every part of every output for leftover
numbers, that look-alikes (phones, dates, amounts) survive, ID consistency
across files and runs, two runs at once, large files, broken files, and a
whole session on the page.

`tests/test_browser.py` uses the page in real browsers: choosing files,
downloading, changing settings from the keyboard, stopping it with Ctrl+C. It is
skipped unless you name the browsers. To run it in the Chrome you already have
(`msedge` works too; `firefox` and `webkit` need
`python -m playwright install firefox webkit` first):

```bash
pip install --require-hashes -r requirements-browser.txt
SCRUBBER_BROWSERS=chrome python -m pytest --no-cov tests/test_browser.py
```

GitHub runs the same suite on every pull request (and on pushes to dev and
main) on Windows and macOS with Python 3.12, and the browser tests on Windows in
Edge, Firefox and WebKit (the engine behind Safari); the results
show as checks on the pull request. See `.github/workflows/tests.yml`.
If GitHub never finds a machine for a job, `.github/workflows/retry-tests.yml`
runs that job again, up to three attempts in total. Real test failures are
never retried.

## How the code is organised

```
scrubber/
  cli.py          command line: options -> run -> printed report
  ui.py           the local page's server (127.0.0.1 only): uploads -> run -> results
  ui_static/      the page itself (HTML, CSS, script; nothing from the internet)
  run.py          one scrub run, shared by cli.py and ui.py
  settings.py     reads and checks settings.ini
  detectors.py    finds SSNs and account numbers in text
  dictionary.py   the Excel account dictionary (read, look up, add, save)
  tables.py       finds the header row of a table
  scrub.py        decides each replacement and applies it to text
  report.py       the on-screen report and the CSV report
  safety.py       the post-save check every handler runs on its output
  handlers/       one file per document type (csv, excel, word, pdf),
                  plus office_zip.py shared by Word and Excel
    pdf_columns.py  finds a PDF table's cells and the heading above each number
tests/            one test file per module, plus end-to-end and browser tests
  offline_guard/  blocks the network in the programs the end-to-end tests start
```

Every file starts with a comment explaining where it sits and how data flows
through it, and every test says what it protects.
