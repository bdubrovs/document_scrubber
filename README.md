# document_scrubber

Removes **Social Security numbers** and **the account numbers you list** from
CSV, Excel, Word and PDF files. It runs entirely on your own computer and never connects
to the internet. Your original files are never changed; scrubbed copies go to
an output folder.

- SSNs become `XXX-XX-XXXX`.
- Account numbers **in your Excel dictionary** become their ID (`ACCT1`). You
  can choose to keep only their last 3 digits (`*****789`) instead. Add, find and
  remove them on the page's **Dictionary** tab, or in Excel.
- **Any other account number stays readable.** The scrubber lists the ones it
  suspects and warns you. You decide: on the page with **Approve**, **Change** and
  **Deny** buttons, or by copying rows from an Excel list into the dictionary. Then
  the files are scrubbed again. Suspected SSNs can be approved on the page too.
- Every change is listed on screen, with the original numbers masked
  in the command line's report and in full on the page in your browser.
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
- [Suspected account numbers](#suspected-account-numbers)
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
layout in the output folder. SSNs and dictionary accounts in file and folder
names are scrubbed too (`Bob 234-56-7890.csv` becomes
`Bob XXX-XX-XXXX.csv`).

The tool refuses to start, and changes nothing, if an output file or the
`--report` file would land on an input file, the dictionary (or its
backups), the list of suspected accounts or the settings file.

| Option | What it does |
|---|---|
| `--out FOLDER` | Output folder (default from settings: `data/scrubbed`) |
| `--dictionary FILE` | Account dictionary to use for this run |
| `--mode dictionary` / `--mode last3` | Replace the accounts in the dictionary with their IDs, or keep their last 3 digits. Both need the dictionary |
| `--settings FILE` | Use a different settings file |
| `--report FILE.csv` | Also save the report as a CSV file |
| `--show-originals` / `--no-show-originals` | Show full original numbers in the report, or mask them even if settings.ini says to show them |
| `--quiet` | Print only failures, the summary, the warning and where the Excel list is |

Exit codes:

| Code | Meaning |
|---|---|
| `0` | Every file scrubbed or skipped. Possible SSNs or unsure numbers may be listed |
| `1` | Some files failed (the rest were scrubbed), or the `--report` file or the Excel list couldn't be written |
| `2` | Nothing was done (bad settings, dictionary or paths), or the scrubbed files couldn't all be put in the output folder |
| `3` | As `0`, but likely account numbers, or a number labelled as an SSN, or written like one inside a longer number, or the digits of an SSN replaced elsewhere in the run, are **still readable** in the scrubbed copies (see [Suspected account numbers](#suspected-account-numbers)) |
| `130` | Stopped with Ctrl+C |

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
   setting on the **Settings** tab (see [Settings](#settings)). See, add and remove
   accounts on the **Dictionary** tab (see [On the Dictionary tab](#on-the-dictionary-tab)).
2. Drop files onto the page, or click **Choose files**.
3. Choose this run's account-number mode and whether to show original numbers
   (ticked when the page opens).
4. Click **Scrub**. A warning about numbers still readable in the copies comes
   first and shows on every tab. Below it, a run of several files has:
   - an **Overview** tab: a table of the files, those that failed, were skipped
     or have warnings first, with each one's counts and download link; then the
     [suspected account numbers](#suspected-account-numbers) of the whole run.
   - a **tab for each file**, in a list at the side: its replacements,
     warnings and a **Download scrubbed copy** link.

   One file by itself shows without tabs. A number that was replaced several
   times is one row, with how often and every place. With numbers masked, rows marked
   **look-alike** are different numbers whose visible digits are the same.

   The scrubbed copies are also saved in the output
   folder, exactly as the command line saves them. The page shows numbers
   **in full**, so you can recognise them. To mask them, for example when
   someone can see your screen, untick **Show original numbers in the results**
   before you scrub. The page doesn't write the Excel list.
5. Decide about the suspected numbers with the buttons in each row, then click
   **Scrub again** (see [On the page](#on-the-page)).
6. When you're done, press Ctrl+C in the terminal window you started it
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
- The list of suspected numbers, the SSNs you approve and the numbers you deny
  are kept only in memory, until the next **Scrub** or until the program stops. The
  page sends back only which rows you chose, never the numbers. Only accounts you approve are saved, in your dictionary.
- The **Dictionary** tab shows numbers **masked** until you tick **Show full account
  numbers**, and the program sends the page no full number before that. A number you
  type there, to add or find it, is never part of an address.
- After you remove an account, the dictionary as it was stays in memory for **Undo**,
  until your next change on that tab or until the program stops.
- **Scrub again** sends the same files from your browser once more, since the
  uploaded copies are already deleted.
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
  "Social Security" is just before it, or it's in a column whose heading has such
  a word. So under "Account or SSN", a 9-digit account that isn't in your
  dictionary is replaced as an SSN. In a PDF table a heading such as "SSN / Phone"
  doesn't count: 9 digits below it are listed, and only replaced where the heading
  comes right before them in the page's text.
- 7 or 8 digits alone in a cell (`78051120` for `078051120`, since spreadsheets
  drop leading zeros): only under a heading that names the SSN and nothing else
  ("SSN", "SSN #", "Social Security Number", "Employee SSN"). Under "SSN / Phone",
  "Account or SSN" or "SSN Verified Date" they are listed instead.
- An SSN joined to more digits or letters (`123-45-6789-01`, `ID-123-45-6789`)
  may be something else: it is left as it is and listed as a possible SSN.
- A possible SSN that you approve on the page: in all of that run's files, however its
  9 digits are grouped (`234567890`, `234 56 7890`, `234.56.7890`), but not
  as part of a longer number.
- Numbers that can't be real SSNs (starting 000, 666 or 9, or with an all-zero
  group) are left alone. Under an SSN heading, or right after a word like "SSN",
  a number of 7 or more digits that isn't replaced is listed as a possible SSN,
  whatever stands between its digits (`123.45.6789`, `123 456 789`).

**Account numbers**
- Any number already in your dictionary, written with at least 6 digits
  (`000012345`, `0000-12345`): always, wherever it appears.
- A dictionary number written shorter (`12345`, because leading zeros were
  dropped): only with account context, as described below. This stops
  ZIP codes and quantities that happen to equal a short entry being replaced.
- A dictionary account that is only **part of a longer number**: replaced when
  it stands in groups separated by spaces with account context, as described
  below (`Account 4433 2211 2026`, with `44332211` in the dictionary), or when
  the groups are all dictionary accounts. Otherwise the whole may be something
  else, such as a card number (`4433 2211 5566 7788`), a reference
  (`44332211-2026`, `Stmt44332211`) or an amount (`$44332211`, `44332211.50`),
  so it is left as it is and listed.
- A dash counts as part of a number only when it joins two parts of it. At the
  edge of a word (`44332211- closed`), or as a long dash before a word
  (`44332211—closed`) or after one (`INV—44332211`), it is punctuation: the number is replaced or listed by
  itself, SSNs too. With an ordinary hyphen (`44332211-closed`, `INV-44332211`)
  the whole is listed.
- An underscore ends a number just as a space does (`ref_44332211`), for SSNs too. It never joins
  digits into one number, except for an account already in the dictionary
  (`AB_7654321` is `AB7654321`).
- `last3` mode can't hide an account of 3 digits or fewer. Written short (`345`) it is neither
  replaced nor listed; with leading zeros (`000000345`) it becomes
  `******345`, which still shows it. Use `dictionary` mode for such accounts.
- **Nothing else is replaced**, in either mode. Other numbers can only be
  suspected.

**Suspected account numbers: listed, not replaced**
- A 6–17 digit number (dashes allowed, or groups of 4 separated by
  spaces) that isn't in the dictionary: when a word like "account", "acct",
  "a/c" or "routing" is just before it, when it follows another account number
  in a list (`Accounts: 12345678, 23456789`), or when it's in a column whose
  header mentions an account. This is what "account context" means.
- In a list, a comma, `;`, `&`, "and" or "or" always joins the next number. With
  only a space or a new line between two numbers, the second counts only if
  the first was itself labelled or in a list, and never across the cells of
  one row in a PDF (a list down a column is fine). So in
  `Paid 12345678 77001122`, where only the first is in your dictionary, the
  second is listed as unsure.
- **In a PDF table**, a number alone in its cell counts as a suspected account
  or an SSN when the first words straight above it, in a row of headings, name one
  ("Account Number", "Acct No", "SSN"). The match stops at a title, another
  heading or a wide blank space; past that, long numbers are listed as unsure.
  The same goes for a table that goes on over the next page without its
  headings printed again.
- Not when an exclude word sits between the keyword and the number
  (`Account holder phone: 5551234567`).

- Last, **a safety net**: a number after an account word, under an account
  heading or in a list of accounts is listed whatever sign stands beside it or
  between its groups (`Account 87654321/01`, `Account 87654321.01`,
  `Account 8765_4321`), with no suggested ID. The same goes for a number after an
  SSN word (`SSN 123 456789`). It is listed whole, and a dictionary account cut
  into groups is named as one (`Account 44 332211`). One exception: a new account
  whose first group is long enough by itself is listed by that group, with an ID
  (`Account 876543 21` as `876543`), so check it before you approve it. Left out are
  dates, times, US phone numbers, ZIP codes, amounts with a currency sign or
  thousands separators and small decimals (`1234.56`, `123.456789`). With thousands
  separators or a decimal point, a dictionary account is still listed, and so are
  9 digits after an SSN word. An amount of 6 or more digits before the decimal point and no such
  sign (`Account fee 123456.78`) is listed.

**Account numbers with letters** (`AB1234567`, `12-AB-34567`)

Letters and digits together are often something else (an invoice, a product
code, a reference), so there are extra rules:
- Any one already in your dictionary, written with at least 6 letters and
  digits: always replaced, wherever it appears. Case, dashes and spaces don't matter
  (`ab-1234567` and `AB 1234567` are `AB1234567`), but leading zeros do, and `AB1234567` is never
  the same account as `1234567`.
- Any other can only be listed. It needs 6–17 letters and digits, at least 4 of
  them digits (so `SAVINGS2` or `COVID-19` never count), and is never an ID: one already in
  the dictionary (`ACC001`) or one shaped like a new one (`ACCT4`). Dates
  such as `15-Jan-2024` or `2024-01-15T10:30` never count either. A longer one (an IBAN)
  is listed as unsure. Then the `[accounts] with_letters` setting decides:

| `with_letters` | In a column headed "Account Number", "Acct No" or "Account #" | After a word like "account" |
|---|---|---|
| `off` | not listed | not listed |
| `column` | listed | not listed |
| `review` (default) | listed | listed |
| `keyword` (older name) | listed | listed |

  "Not listed" means nobody tells you: such a number stays readable without a
  warning. So does one with letters that has no such column or word near it,
  under every setting.

  In a list (`Accounts: AB1234567, 12345678, CD7654321`), every value counts as
  being after the word. Digits-only numbers in it are always listed.

  One right after another account with only a space between, and no such word
  (`Paid AB1234567 CD7654321`), is listed as unsure under `review` and
  `keyword`.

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
  Numbers under the old account column are then listed as likely accounts,
  wrongly. This happens when:
  - there is no empty row between the two tables;
  - after the empty row comes a total row with a number or formula in it, and
    the second table's headings directly below that;
  - the second table has a column headed "Account Closed" right where the
    account column was.

  So for a sheet with several tables, look at the place given in the list
  before you add a number to the dictionary.
- **Empty rows inside a titled table:** the header stays in force, unless the
  next row of two or more cells holds only labels. A row with a number, a
  formula, "n/a", "none" or "unknown" in it, or with "Account closed" in the
  account column, is not one. A row of ordinary words ("Eve / moved / ok") looks
  the same as labels, so it ends the header: digits-only accounts below it are
  listed as unsure, and ones with letters are not listed. A note
  such as "Account frozen" there is taken for a new header, so ones with
  letters below it can be missed too.
- **Rows below the table** still count as part of it: a footer such as
  "Phone / 5551234567" under an account column is listed as a likely account.
- **Not recognised below a title:** a header spread over two lines, one with a
  full date in a label ("Balance 01/31/2026"), or one whose first row of data
  has no numbers at all. The same goes for a CSV that separates cells with
  semicolons, tabs or pipes but has commas in both its titles and its amounts.
  Digits-only accounts there are listed as unsure; ones with letters are not
  listed.

These rules decide what is listed and how sure the list is, and where a plain
9-digit SSN is found. Accounts in the dictionary are replaced anywhere.

**Left alone and not listed:** phone numbers, dates, money amounts
(`$12345678`, `1,234,567.89`) and short numbers. Other long numbers with no
account word nearby are listed as unsure.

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
rule below. Left empty, it works too: no account number is replaced, and the
suspected ones are listed.

```bash
mkdir -p data && cp -n accounts.template.xlsx data/accounts.xlsx
```

This creates the `data/` folder if needed and never overwrites a dictionary
that is already there (`-n`).

- **A run never changes the dictionary.** It only reads it, in both modes. You
  add the accounts: by hand, from the
  [Excel list](#with-the-excel-list), on the page's
  [Dictionary tab](#on-the-dictionary-tab), or by approving them
  [on the page](#on-the-page). Only the page writes to it: **Scrub again** adds
  the accounts you approved, and the Dictionary tab adds or removes the one you
  choose. New accounts are new rows at the bottom.
- **Matching ignores leading zeros, dashes and spaces**, because Excel often
  turns `000012345` into `12345`. This means `12345` and `0012345` count as
  the same account.
  Every other comparison works the same way. After `000123456` is replaced,
  the re-check of the saved file fails it if the same account is still
  readable written another way (`123456`, `0000123456`, `000-123456`; 6+
  digits). The list of suspected accounts shows a number written several ways
  only once.
- **IDs** can be any text; `ACCT` plus a number is what the scrubber suggests.
  Its suggestions count on from the highest `ACCT` number in the file (`ACCT4`
  after `ACCT3`; `ACCT0005` counts as 5). IDs in another format (`ACC001`,
  `CUST-7`) don't affect them.
- **An account in the dictionary is replaced everywhere**, with or without a
  label, in every file. So add a number only when you're sure: a wrong one is
  replaced in every later file too.
- **Rows added by earlier versions.** They added every number that looked like an
  account by themselves, so some may be wrong guesses. Those rows are at the
  bottom, with `ACCT` IDs; the oldest backup
  (`accounts.backup-20261213-153000.xlsx`) shows what was there before. Remove
  wrong ones on the Dictionary tab. If you delete rows in Excel instead, keep the
  one with the highest `ACCT` number: its ID would be suggested again for
  another account.
- Scrubbed files are placed in the output folder only at the end of a run. If
  it is interrupted before that, nothing is written there.
- **Close the dictionary in Excel** before running; the tool stops if Excel
  has it open.
- **Two runs at once** (two terminals, or the command line and the page) are
  safe: runs only read the dictionary, and the page locks it while it adds or removes accounts. Two command-line runs write the
  same Excel list, though: the last one to finish wins.
- If the file has a problem (missing columns, one number with two IDs, one ID
  for two numbers, a row with only a number or only an ID, a note next to a
  number such as `12345678 (closed)`), the tool stops
  and names the rows before changing anything.

### On the Dictionary tab

The tab lists every account in the dictionary, the newest first. The numbers are
masked until you tick **Show full account numbers**.

- **Find:** type part of a number or an ID. Dashes and leading zeros don't matter.
  At most 1,000 accounts are shown; search to find others.
- **Add:** type the number and click **Add**. It is replaced in every later run, by
  the next `ACCT` ID or by an **Account ID** you type yourself, such as `SMITH-1`.
  The tab refuses:
  - an account that is already there (it names its ID);
  - a number with a note or other signs beside it, with fewer than 4 digits
    (zeros at the start don't count), or with more than 30 letters and digits;
  - something that looks like an account ID;
  - an SSN: one written `123-45-6789`, or one you approved as an SSN on the Scrub
    tab. Nine plain digits are accepted with a warning, as they can be either;
  - an ID of your own that another account has (`smith1` counts as `SMITH-1`), that
    contains an account number from the dictionary or an SSN you approved, or that is `ACCT` and a number.
    It starts with a letter and has at most 30 letters, digits, dashes and
    underscores, with at most 8 digits.
- **Remove:** happens at once, with an **Undo** beside the message. Later runs leave
  that number readable; copies you already made don't change. Undo works until your
  next change on the tab, and only while nothing else has changed the file.
- **A removed `ACCT` ID is never given to another account**, so in an old copy it always
  means the same one. IDs you typed yourself aren't remembered once removed: don't use
  them again for another account. The highest number used is stored in the workbook's properties
  (`Scrubber last ACCT number`). If another program saves the file without them, it
  is lost, and numbering goes on from the highest ID in the file.
- **In your workbook** the removed row is emptied, not deleted, together with your own
  columns next to it, so a note can't end up beside another account. Formulas in those
  columns stay. All other rows stay as they are. Excel works out every formula again
  when you open the file; until then other programs may show them empty.
- **To correct a number,** remove it and add the right one. It gets a new ID.
- **Backup:** one dated copy is saved before your first change, not one for each click
  (see `backup_dictionary` in [Settings](#settings)). A new one is made when something
  else changed the file in between.
- Nothing is saved if the dictionary is open in Excel, is read-only, isn't an `.xlsx`
  file, has changed since the page showed it, or holds something that saving would lose: macros,
  pictures, charts, comments with replies, slicers, form controls, data connections,
  sparklines, formulas that fill several cells (such as `=SORT`), dropdown lists that
  take their values from another sheet, or some conditional formatting (such as data
  bars). The tab
  says which. You can look at the list during a scrub, but not change it.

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
saved. A new `dictionary` path is saved only if that file can be used: it exists, its
first sheet has the **Account Number** and **Account ID** headers, its rows have no
problems and it isn't open in Excel. The **Dictionary** tab then shows the new file. Saving is refused while a run is in progress; the next run, on the
page or the command line, uses the new values. If the file already has a
bad value (say, from a typo in a text editor), the tab still opens and shows
which setting to fix.

| Section | Setting | Default | Meaning |
|---|---|---|---|
| `[paths]` | `dictionary` | `data/accounts.xlsx` | Account dictionary |
| | `output_folder` | `data/scrubbed` | Where scrubbed copies go |
| `[accounts]` | `mode` | `dictionary` | `dictionary` (IDs) or `last3`; either way only for accounts in the dictionary |
| | `keywords` | `account, acct, a/c, routing` | Words marking an account number |
| | `exclude_keywords` | `phone, tel, fax, zip, date, amount, invoice` | Words that cancel a keyword |
| | `min_digits` / `max_digits` | `6` / `17` | Length range for suspected account numbers. A labelled number that is shorter is not listed |
| | `with_letters` | `review` | Which suspected account numbers with letters are listed: `off`, `column`, `review` or `keyword` (see [What gets scrubbed](#what-gets-scrubbed)) |
| | `backup_dictionary` | `yes` | Save a dated copy of the dictionary before the page changes it |
| `[ssn]` | `replacement` | `XXX-XX-XXXX` | Replacement text (no digits allowed) |
| | `keywords` | `ssn, social security, ss#, ss no` | Words marking a plain 9-digit SSN |
| `[report]` | `show_originals` | `no` | Show full originals in the command line's report. The page has its own checkbox |
| | `review_numbers` | `yes` | Also list long numbers with no label |

The old `new_id_prefix` and `new_id_digits` settings no longer do anything:
suggested IDs are always `ACCT1`, `ACCT2` and so on. A settings file that still
has them loads fine; their values are ignored.

A misspelled setting or bad value stops the run and names the setting.

## The report

```
Scrubbing 3 files with settings.ini (dictionary: data/accounts.xlsx)

statements.xlsx
  Sheet1!B2  account  ******345   -> ACCT1
  Sheet1!C2  SSN      ***-**-6789 -> XXX-XX-XXXX
  Sheet1!C3  SSN      ***-**-7890 -> XXX-XX-XXXX

letter.docx
  body, paragraph 3  SSN  ***-**-1120 -> XXX-XX-XXXX

notes.pdf   SKIPPED: image-only PDF (needs OCR)

Suspected account numbers: NOT replaced
  Likely accounts (1)
    *****891  under an account heading   statements.xlsx: Sheet1!B3; letter.docx: body, paragraph 4
  Unsure (1)
    *****432  long number with no label   letter.docx: body, paragraph 7

Summary: 2 scrubbed, 1 skipped | 3 SSNs, 1 account number
WARNING: 1 likely account number is STILL READABLE in the scrubbed copies.
Full list: data/accounts.suspected.xlsx (holds FULL numbers: keep it private)
Output: data/scrubbed
```

The command line masks originals: SSNs show the last 4 digits, account numbers the last 3.
`--show-originals` prints them in full (with a warning line). Remember that
your terminal and any saved report keep what's printed.

## Suspected account numbers

An account number that isn't in the dictionary is **not replaced**. After each
run, the numbers the scrubber noticed are listed once for the whole run, each
with the reason and where it is:

| Group | Reasons shown | What it means |
|---|---|---|
| **Likely accounts** | contains an account number from your dictionary; under an account heading; after an account word; in a list of account numbers; the letters before it may be part of the number; under an account heading, but looks like a phone or ZIP; labelled as an account, but it is not clear where the number starts or ends | Probably an account. Gives the warning and exit code `3` |
| **Possible SSNs** | the same digits were replaced as an SSN elsewhere in this run (whatever label this one has); looks like an SSN inside a longer number; labelled as an SSN, but not written like one (these three give exit code `3`); 9 digits with no label | Could be an SSN. Gives the warning. If it is one, approve it on the page; don't add it to the dictionary |
| **Unsure** | right after another number; labelled as an account, but longer than one usually is (`max_digits`, 17); long number with no label; no label, and the letters before it may be part of the number | Usually something else, such as an order number |

- The page shows numbers in full unless you untick the checkbox. The command line
  masks them (last 3 digits) on screen and in the `--report` file, also where
  they are part of a file name, unless you use `--show-originals`.
- The screen shows the first 50 of each group and 3 places for each number. The page
  shows the first 1,000 of each group, and every place of a number when you click its
  place. A line or a total always says how many more there are.
- In the `--report` file each number and file is a row of type `suspected
  account`, `possible SSN` or `long number`. Likely accounts and possible SSNs
  are all there; after 1,000 unsure ones a row says how many are left out.
- A number that **contains an account number from your dictionary** gets no
  suggested ID, because the longer number may be something else. If the whole of
  it should be hidden, add it to the dictionary yourself. That works for
  numbers joined by dashes or spaces. One with a slash, a currency sign or a
  decimal part (`44332211/2026`, `$44332211`, `44332211.50`) is never replaced:
  change it in the document itself.
- With up to 3 **capitals before it that may be part of the number** (`AB 7654321`, labelled or
  not), only the digits are listed, with no suggested ID: look at the document to see
  whether the account is `7654321` or `AB7654321`, and add that one.
- **An account with a word joined to it** (`87654321-paid`) gets no suggested ID either:
  add only the number.
- `review_numbers = no` leaves out only the long numbers with no label.
- **What is not listed:** phone numbers (`555-123-4567`), dates, money and
  decimals (unless the digits are those of a dictionary account), numbers right after an exclude word (phone, date, zip, amount,
  invoice ...) or in a column headed with one, numbers shorter than
  `min_digits` (6), numbers with letters and no label, and anything in pictures
  or in files that failed or were skipped.

### On the page

Each row shows the number (masked if you unticked the checkbox), its type and one place. Click the
place to see why it is listed and everywhere else it is. Then click:

| Button | What **Scrub again** will do |
|---|---|
| **Approve** | Treat it as what it looks like: add the account to the dictionary, or replace the SSN |
| **Change to SSN** / **Change to account** | Treat it as the other one. **Change to SSN** is there for every plain number of 7 to 9 digits (an SSN stored as a number loses its leading zeros) |
| **Deny** | Nothing: it stays readable, and moves to **Denied** below the list |

Nothing changes until you click **Scrub again**. Until then the row stays where it is,
and **Undo** beside it takes the decision back, also after **Deny**. **Scrub again** scrubs the same files again and says which IDs the accounts got.

- **Approved accounts** are saved in the dictionary, so every later run replaces
  them too. Each gets the next `ACCT` ID, unless you type your own in **ID (optional)**
  in its row, with the same rules as [on the Dictionary tab](#on-the-dictionary-tab).
  If one ID can't be used, nothing is added and the page says which number it is about. **Approved SSNs** are never saved: they are replaced in these files, and
  a new **Scrub** lists them again.
- **Denied numbers** stay denied while you scrub the same files again. To take one
  back after that, open **Denied** below the list and click **Undo**. A new
  **Scrub** forgets it and lists them again. Denied SSNs and accounts are still
  readable in the copies.
- **No Approve button** means the number can't be added as it stands, for
  example because a word is joined to it or it is part of a longer number. If it is an
  account, add the right number on the [Dictionary tab](#on-the-dictionary-tab).
- If the dictionary is open in Excel, or a file was changed or moved since you chose it,
  nothing is added and your decisions stay on the page.
- If a number was in a **file name**, the new copy has a new name. The page names the
  earlier copy, which still shows the number: delete it from the output folder.

### With the Excel list

The command line also writes `accounts.suspected.xlsx` next to
the dictionary (named after it). It holds the **full numbers**, so keep it
private and don't share it with the scrubbed files. On macOS and Linux only you
can open it. Each command-line run replaces it, and one that finds nothing
deletes it. A run that makes no scrubbed copy, or a run on the page, leaves it
as it is, so delete it yourself when you no longer need it.
The scrubber never scrubs any file whose name ends in `.suspected.xlsx`, whichever
dictionary it belongs to, and refuses to put another file in the place of the current one.

To approve accounts:

1. Open `accounts.suspected.xlsx` and find the rows that really are accounts.
2. Copy their **Account Number** and **Account ID** cells (columns A and B) to the
   bottom of your dictionary, under the same headers. Leading zeros stay. Never
   add an SSN; that is why possible SSNs have no ID there.
3. Save and close the dictionary, and run the scrubber again on the **original**
   files.
4. If the place was a **file name** or folder name, delete the earlier scrubbed
   copy: the new one has a new name, and the old name still holds the number.

The IDs are suggestions for the dictionary as it was during that run. Once you
have added other rows to it, by hand or on the page, run again for a fresh list before
you copy more. Numbers you don't add are listed again after every run.

If a kind of label is missing, add it (for example `member id`) to
`keywords` in `settings.ini`; numbers after it are then listed as likely.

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
- Password-protected files, old `.xls` and `.doc` files, and images. A
  `.docx` or `.xlsx` that is password-protected, damaged, or really an older
  format with a new extension fails, and the message says how to fix it: open
  it in Word or Excel and save it as a new file without a password. A `.pdf` that
  is password-protected, empty, damaged or cut off early (an incomplete
  download) fails too, with its own advice. If enough of a cut-off PDF is left,
  it is repaired and scrubbed instead.
- Pictures, embedded objects other than Excel/Word files, and other
  unrecognised parts: a warning names them, and if such a part visibly holds
  an SSN or an account in the dictionary the whole file fails instead.
  Labelled accounts that aren't in the dictionary are listed.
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
numbers, that look-alikes (phones, dates, amounts) survive, that unlisted
accounts are listed and left alone until approved, ID consistency across files and runs, two runs at once, large files, broken files, and a
whole session on the page.

`tests/test_browser.py` uses the page in real browsers: choosing files,
moving between the results' tabs, approving and denying suspected numbers,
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
  confirm.py      checks what was approved or denied on the page, adds the accounts
  manage.py       the Dictionary tab's rules: list, find, add, remove, undo
  dictionary.py   the Excel account dictionary (read, look up; only confirm.py and manage.py change it)
  tables.py       finds the header row of a table
  scrub.py        decides each replacement and applies it to text
  suspects.py     merges suspected account numbers of all files into one list
  report.py       the on-screen report, the CSV report and the Excel list
  safety.py       the post-save check every handler runs on its output
  handlers/       one file per document type (csv, excel, word, pdf),
                  plus office_zip.py shared by Word and Excel
    pdf_columns.py  finds a PDF table's cells and the heading above each number
tests/            one test file per module, plus end-to-end and browser tests
  offline_guard/  blocks the network in the programs the end-to-end tests start
```

Every file starts with a comment explaining where it sits and how data flows
through it, and every test says what it protects.
