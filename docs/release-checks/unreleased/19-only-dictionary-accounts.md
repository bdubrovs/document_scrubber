---
pr: 19
title: Replace only accounts in the dictionary, list the others
commits: [fb94f51, 9a09617, 71a5e43, e3d013d, 727d5c4, 918bb8d, 9e42426, 5d116ec, 5750206, 3bdadbf, 65d28e5, 3d63077, 87f57fc, a31a747, df5a5b1, 56bd557, d1d0bb3, 841bcfd, 623e8ba, ec93253, a35fc78, 23f56df, 58b5fad, e213535, 32dfd5a, 68d7d07, 30d87c7, 2ed190a, 378f806, bc09afc, 254eee2, a155e28, 9026087, 73a57f3, 47b4ed2, b9b97c5, 98555dd, 2cf2bd4, a7954da, 2999255, c0c8818, a606fbb, c0003cf, da707b8, 2efb199, b21fc63, 826801c, caa3d82, a6a6467, 8145c72, c4737c4, d61f7d4, 4ebca62, d4437e7]
areas: [scrubber/run.py, scrubber/scrub.py, scrubber/suspects.py, scrubber/report.py, scrubber/dictionary.py, scrubber/detectors.py, scrubber/safety.py, scrubber/cli.py, scrubber/ui.py, scrubber/ui_static, scrubber/handlers/office_zip.py, scrubber/handlers/word_handler.py, scrubber/handlers/excel_handler.py, scrubber/handlers/pdf_handler.py, README.md, settings.example.ini, accounts.template.xlsx]
resolves: []
---

## Verified before merge to dev
- Automated, on d4437e7: 1,537 tests pass on macOS with Python 3.12, 99% coverage. The 7 browser tests pass in Chrome.
- **Nothing lost:** 12 made-up sets of files, with every account already in the dictionary, were scrubbed by the version before this rule and by this one. All 132 outputs had the same content.
- **Accounts that aren't listed:** in 25 made-up sets of files, every one stayed readable, was listed as likely, and was on no screen in full. Every SSN and dictionary account was gone.
- **Dictionary accounts and SSNs beside other things:** 120,000 random text and mode combinations, on 2efb199, were compared with 73a57f3, with every kind of dash, slashes, dates, phones, amounts, words and longer numbers. Everything newly replaced was a valid SSN or a dictionary account, by itself or in a table cell of its own. None of either was silent.
- **After the second review:** 60,000 more of those texts, 30,000 values under random headings and 30,000 ordinary texts and table cells, on a6a6467 and the texts again on 8145c72, were compared with b21fc63. Nothing was newly replaced. No longer replaced are only 7 or 8 digits under headings that name more than the SSN; they are listed. The ordinary texts gave 16% fewer entries on the list.
- **After the third review, on d4437e7:** two labelled accounts and an SSN were cut in every way into 2 or 3 groups with ten signs, 1,280 texts. All but 19 are replaced or listed whole, the dictionary account by name; the 19 are new accounts under the known limits below. 50,000 random texts in two modes, 20,000 values under headings and 30,000 ordinary texts were compared with d61f7d4. Nothing was newly replaced or no longer replaced, and the ordinary texts gave the same number of entries. Only new numbers in an unusual layout after an SSN are no longer listed, as intended.
- **Whole files:** 1,000 random Word, Excel, PDF and CSV files on d4437e7. None was refused, nothing was silent, and scrubbing them again replaced nothing.
- **Names and headings:** 120 random sets of numbers used as file names, sheet names and headings, on d4437e7. None showed in full on the screen, in the report or in the page's data.
- **The page:** choosing a file and clicking Scrub at once, 200 times in Chrome on da707b8, most with slowed answers, never failed. The page before that commit failed 71 times out of 200.
- **Dictionary:** its bytes are the same after a run, in both modes, also when a file fails. No backup or lock file appears.
- **Approving:** two accounts copied from the Excel list, one with letters, were replaced everywhere in the next run. Scrubbing those copies again changed nothing.

## Check before merge to main
- [ ] **RC-19-01** · verify: manual · areas: command line, page
  **What:** a real statement with an account that isn't in the dictionary gives a clear warning.
  **How:** scrub a copy of one on the command line, then on the page.
  **Expected:** both warn that a likely account is STILL READABLE and list it masked, with the reason and the place. On the page the warning is easy to notice. The scrubbed copy still holds it. The command line ends with exit code 3.
- [ ] **RC-19-02** · verify: manual · areas: excel list, dictionary
  **What:** approving accounts from the Excel list works in real Excel.
  **How:** open `accounts.suspected.xlsx` beside a copy of the dictionary. Copy columns A and B of two rows, one with leading zeros, to the bottom of the dictionary. Save, close, and scrub the original files again.
  **Expected:** Excel opens the list without a repair message. The leading zeros are kept. Both accounts are replaced with those IDs and are no longer listed.
- [ ] **RC-19-03** · verify: manual · areas: dictionary
  **What:** a run never changes the dictionary.
  **How:** note the file's size and modified time, then scrub files with accounts that aren't in it, on the command line and on the page.
  **Expected:** size and time are the same, and there is no new backup.
- [ ] **RC-19-04** · verify: manual · areas: last-3 mode
  **What:** last-3 mode uses the dictionary.
  **How:** scrub a real file with `--mode last3` and a real dictionary, then once more with a dictionary path that doesn't exist.
  **Expected:** only accounts in the dictionary are masked and the others are listed. Without the file, the run stops and says that the dictionary wasn't found.
- [ ] **RC-19-05** · verify: manual · areas: detection, safety check
  **What:** an account inside a longer number is listed, and the file is still scrubbed.
  **How:** in a copy of a Word file, write a dictionary account by itself, then the same account followed by `-2026`. Scrub it.
  **Expected:** the first is replaced. The second is unchanged and listed as "contains an account number from your dictionary", with no ID in the Excel list.
- [ ] **RC-19-06** · verify: manual · areas: release
  **What:** this isn't released to `main` before approving on the page (feature 2) is in.
  **How:** check that the pull request for feature 2 is merged into `dev`.
  **Expected:** it is.
- [ ] **RC-19-07** · verify: manual · areas: csv, ssn heading
  **What:** SSNs that lost their leading zeros are replaced.
  **How:** in Excel, type made-up SSNs that start with 0 and 00 as plain numbers under the heading "SSN". Save as CSV and scrub it.
  **Expected:** every one is replaced. Nothing under "SSN" is offered an account ID. Under a heading such as "SSN Verified Date", dates stay and are listed.
- [ ] **RC-19-08** · verify: manual · areas: page, downloads
  **What:** downloads get the right name in Safari.
  **How:** in Safari, scrub a file with an accent in its name on the page and click its download link.
  **Expected:** the file is saved under its own name, not as "0", and the page stays open.

- [ ] **RC-19-09** · verify: manual · areas: suspected list
  **What:** the list stays short enough to read on real statements.
  **How:** scrub copies of a few real statements and read the "Likely accounts" and "Possible SSNs" groups.
  **Expected:** they hold few dates, amounts and other numbers that are clearly no account.

## Known limits
- Older checks that expect a new account to be replaced or added to the dictionary no longer apply as written. The files for PR 1, 4, 5, 7, 9, 17 and 18 say which, and what to expect instead.
- A dictionary account written as an amount (`$44332211`, `44332211.50`) or glued to letters (`Stmt44332211`) is listed, never replaced. A real amount with the same digits as an account is listed too.
- A dictionary account with thousands separators (`44,332,211`) or another unusual sign between its groups (`4433/2211`) and no account word before it, or run straight into an amount (`$1,250.004433 2211`), is neither replaced nor listed.
- A labelled number written like an amount (`Account 87,654,321`, `Account 876.54321`, `Account $87654321`), a date or a phone is not listed. With thousands separators or a decimal point, a dictionary account and 9 digits after an SSN word are.
- A new account whose first group is long enough by itself is listed by that group only: `Account 876543 21` as `876543`, with a suggested ID. Check it before approving it.
- Under a mixed heading such as "Account or SSN", a 9-digit account that isn't in the dictionary is replaced as an SSN.
- A new number in an unusual layout after an SSN and a comma (`SSN 123-45-6789, 8765/4321`) is not listed, unless it has 9 digits or the list also holds accounts.
- An amount of 6 or more digits before the decimal point, with no currency sign or thousands separator, is listed when an account word is before it.
- On a PDF page only a heading that names the number itself counts, so numbers under "SSN / Phone" in a PDF table are listed as unsure or likely, not as possible SSNs.
- A Word file is refused when a whole SSN or account is followed by more digits, or by a tracked insertion, with no space between.
- A file is refused when the same digits are replaced as an SSN in one place and stand in another without an SSN label. For an SSN that lost its zeros this can be 7 or 8 digits.
- For `ab 7654321` in small letters only the digits are listed, with a suggested ID. Check the letters before approving it.
- In a PDF table, a suspected new account can be missing from the list when it is run together with letters before it and shares digits with a listed longer number.
- In a PDF table, a dictionary account run straight into the next cell can be listed instead of replaced.
- **Open finding:** an ID that contains a dictionary account number (`CUST-44332211` for 44332211) isn't pointed out, and files where that account is replaced are refused.
- In a PDF table, the first cell below the headings can be listed as a likely account because the last heading, "Account Number", comes right before it in the page's text. It is never replaced.
- A second scrub can change three things: the second number in `SSN: 123-45-6789 234567890` is replaced; in `last3` mode, a masked account followed by 2 and then 4 digits (`*****211 77 4111`) reads as an SSN; and a short dictionary account (`12345`) after a replaced SSN can come within reach of an account word.
- If the program is killed while it writes the Excel list, openpyxl's own temporary files can stay behind in the system's temp folder.
- When a scrubbed copy is scrubbed again, an account with letters right after a replacement (`ACCT4, CD7654321`) is no longer listed. Scrub the originals.
- Account numbers with letters, or with a slash, and no label are not listed.
