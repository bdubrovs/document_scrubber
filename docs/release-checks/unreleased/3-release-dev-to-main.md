---
pr: 3
title: "Release: dev into main (document scrubber and local browser page)"
commits: [2efd330, 7ac25f7, daf1f05, dfafbad, df3d974]
areas: [scrubber/detectors.py, scrubber/safety.py, scrubber/dictionary.py, scrubber/cli.py, README.md, tests/test_end_to_end.py, tests/offline_guard/sitecustomize.py, tests/test_safety.py, tests/test_detect_accounts.py, tests/test_dictionary.py, tests/test_cli.py]
resolves: []
---

# Release testing: dev into main

Everything in this release (#1, the scrubber, and #2, the browser page) was
tested again as a whole before merging into main: from single functions up
to the real programs, then by hand on the page as a normal user. All numbers
used are made up.

## Summary

- **Result:** ready to merge once CI is green, apart from the manual checks
  listed under "Check before merge to main", which need your own files,
  Windows/Linux machines, or Microsoft Office.
- **Bugs found and fixed:** 3 real bugs (one could silently give one ID to
  two different accounts), plus 2 small usability fixes. Each fix has tests
  that fail without it.
- **Tests:** 694 → 739 tests; coverage 97.97% (line + branch).
- **Review:** an independent review of the fixes found no critical issues and fuzzed the new safety check against the old one on 200,000 random cases (no differences); its 7 small suggestions were all applied.

## Bugs found and fixed

| # | Severity | What went wrong | Fix |
|---|---|---|---|
| 1 | **High** (data integrity) | Two runs finishing at the same moment (two terminals, or the command line and the page) both saved the dictionary; the later save dropped the other run's new rows. Both reported success, and their files used the **same IDs for different accounts** (reproduced 4 out of 4 times with 3,000 new numbers each). | The save now holds an operating-system file lock (released automatically if the program crashes). The second run stops with "changed while the run was going", exit code 2, and writes no files. |
| 2 | **High** (wrong replacements) | A date written with dashes after an account word ("Account opened 2026-07-12", "Account closed on 2025-11-30") or in a column like "Account Open Date" was treated as a new account number: replaced with an ID and **added to the dictionary**, after which that date was replaced in every file of every later run. Re-scrubbing a scrubbed PDF triggered it on every line. | Dashed dates (2026-07-12, 07-12-2026, 15-01-2026) are never new account numbers. A number already in the dictionary still matches anywhere. |
| 3 | Medium (looks like a hang) | The safety check that re-reads every saved file searched once per replaced number: a 5,000-row workbook took **78 s**; 20,000 rows would take about 20 minutes. | One search per number *shape*: the same run now takes **7 s**. Proven identical to the old check on edge cases and 3,000 random cases. |
| 4 | Low (usability) | Ctrl+C printed a Python traceback (no data in it). | A short message and exit code 130. |
| 5 | Low (docs) | Links (symlinks) inside folders are skipped on purpose, but the README didn't say so. | README now says so. |

## Verified before merge to main

### 1. Automated suite (unit and integration)
- **This Mac, Python 3.9.6 (the project's .venv):** 739 passed, 97.97% coverage.
- **Fresh clone + clean install, Python 3.15.3** (a version newer than CI uses):
  `pip install --require-hashes` from `requirements.txt` worked exactly as the
  README says; the 694 tests of dev at dbb83b3 passed (98.07%), and the run
  left the working tree clean (no stray files).
- **GitHub CI on PR #3:** Windows, macOS and Linux × Python 3.9 and 3.12. All 12 checks passed at df3d974 (6 for the pull request, 6 for the push to dev).

### 2. End-to-end tests (new: `tests/test_end_to_end.py`, 11 tests)
They start the real programs as separate processes, with the network blocked
inside them, over a seeded set of made-up records: a 40-row CSV, a two-sheet
workbook (half the account numbers stored as numbers), a Word letter (header,
footer, table, an SSN split across bold and plain text), a 3-page PDF, and a
file whose name holds an SSN. Checked:
- **No leftovers anywhere:** every part inside .docx/.xlsx files, every PDF
  stream and its raw bytes, file names, the screen output and the CSV report.
- **Look-alikes survive:** phones, dates, amounts, ZIP codes, order numbers.
- **Consistency:** one ID per account across all four file types; existing
  dictionary rows unchanged; IDs without gaps; a backup made; a second run
  reuses IDs; re-scrubbing output finds nothing.
- **Modes and failures:** last-3 mode leaves the dictionary untouched; broken
  .docx/.pdf/.xlsx and an empty CSV fail one by one (exit 1) while the rest
  are scrubbed.
- **Structure kept:** sheets, rows, paragraphs, table size, bold formatting, page count.
- **Scale:** a 20,000-row CSV plus a 5,000-row workbook (25,000+ new IDs) in about 7 s.
- **Two runs at once:** never one ID for two numbers; a losing run publishes nothing.
- **The page server:** a full session (open, upload all files, scrub, download
  every file, run again, Quit). Downloads are byte-identical to the saved
  files; old download links stop working; Quit exits cleanly and leaves no
  uploaded copies. Wrong secret, wrong address and wrong origin are refused.

### 3. Edge cases run by hand (real programs, this Mac)
| Case | Result |
|---|---|
| Ctrl+C three seconds into a 60,000-row run | Nothing written, dictionary unchanged, no backup or temp files; the next run worked |
| Dictionary open in Excel (lock file present) | Stopped: "dictionary is open in Excel"; exit 2; nothing written |
| A folder linking to itself, a linked file | No endless loop; links skipped; everything else scrubbed |
| Password-protected PDF / image-only PDF | "FAILED: PDF is password-protected" / "SKIPPED: image-only PDF (needs OCR)"; neither copied |
| Accents, emoji, spaces, long nested folders | All scrubbed, folder layout kept, an SSN in a name replaced |
| Output folder not writable | Clean error, exit 2, dictionary unchanged |

### 4. Offline, enforced by the operating system
macOS's sandbox denied **all** network access (confirmed: curl could not
connect). The command line scrubbed all five files normally. The page, with
only this computer's own address allowed, uploaded, scrubbed and quit
normally. This covers RC-1-06 on macOS.

### 5. Outputs opened by readers other than the libraries the scrubber uses
- **PDF (Apple PDFKit, what Preview uses):** text extracted as a select-all copy would; no planted number; dates, amounts and phones intact. Quick Look shows each replacement where its number was.
- **Word (`textutil`, Apple's converter):** opens; no planted number.
- **Quick Look:** previews made for the .pdf, .docx, .xlsx and .csv outputs; the workbook's layout is kept.

### 6. The browser page, used like a normal user would (built-in browser, macOS)
- Opened from the printed address; settings shown; Scrub disabled until files were chosen.
- Six files chosen one by one (CSV, Excel, Word, PDF, an SSN-named CSV, a broken .docx); Remove and re-add worked.
- **Scrub (dictionary mode, originals masked):** the same totals as the command line on the same files (79 SSNs, 96 account numbers, 14 new IDs, 50 numbers to review, 1 failed). Masked originals only; the SSN-named file shown as "Ann XXX-XX-XXXX.csv"; no planted number anywhere in the page's text or HTML.
- **Numbers to review:** lists the unlabelled order numbers (masked); phones, dates and ZIP codes are not listed.
- **Downloads:** all five byte-identical to the output folder, with the right names; clicking one downloads it and the page stays put.
- **Second run in last-3 mode:** `*****021` style, no dictionary rows; run 1's download links now answer "replaced by a newer run".
- **Show original numbers:** full numbers shown only when ticked, under a bold notice.
- **Narrow window (420 px):** usable; a long folder path runs a few pixels past its box (cosmetic).
- **Quit:** "Document scrubber stopped", exit code 0, port closed, no uploads or work folders left.
- **Security:** a one-character change to the secret gives 403 (RC-2-05); no secret gives 403; the Mac's own network address is refused, since the page listens on 127.0.0.1 only (RC-2-04).
- **Crash cleanup (RC-2-07):** uploaded a file, then killed the page (`kill -9`). The upload copy stayed in the temp folder. Restarting within 5 minutes kept it and printed the expected note; restarting 11 minutes after the crash deleted it, and the page then quit with exit code 0.

## Release checks from #1 and #2

| Check | Status |
|---|---|
| RC-1-04 PDF truly redacted | Done with a made-up statement (PDFKit text has no planted numbers). Repeat with a real statement. |
| RC-1-05 scanned PDF skipped | **Done** |
| RC-1-06 runs with no network | **Done** on macOS (sandbox denies all network) |
| RC-1-07 open dictionary | Done with a simulated Excel lock file; repeat with Excel really open |
| RC-2-04 another computer can't reach the page | **Done** (refused on the LAN address; listening on 127.0.0.1 only) |
| RC-2-05 tampered secret | **Done** |
| RC-2-06 review list useful | Done on made-up data; repeat with a real statement |
| RC-2-07 crash cleanup | **Done** on macOS |
| RC-1-01, 02, 03, 08; RC-2-01, 02, 03 | **Need you** (below) |

## Check before merge to main
These need your real files, Microsoft Office, Google exports, or other
machines, so they were not done here.
- [ ] **RC-1-01** real dictionary read, matched and extended (open the copy in Excel)
- [ ] **RC-1-02** Google Sheets export scrubbed, opened in Excel
- [ ] **RC-1-03** Google Docs export and a real Word file with tracked changes, opened in Word (no repair prompt)
- [ ] **RC-1-04** a real statement PDF: copy all text, check nothing is left
- [ ] **RC-1-07** with Excel really holding the dictionary open
- [ ] **RC-1-08** a dictionary last saved by Google Sheets keeps every row
- [ ] **RC-2-01 / RC-2-02** the page on Windows and on Linux (the automated page tests pass there in CI; a real browser wasn't tried)
- [ ] **RC-2-03** the page in a second browser (Safari, Firefox or Edge); only Chromium-based browsers were used so far
- [ ] **RC-2-06** the review list on a real statement

## Known gaps and accepted risks
- Unchanged from #1 and #2: no OCR (text in pictures isn't read), Excel charts may be dropped, PyMuPDF is AGPL (internal use only).
- **Copying text out of a scrubbed PDF** lists each replacement after the line's text, not beside its label (the replacement is drawn on top of the page). It looks right on screen. Fix 2 stops this from causing wrong replacements on a second run.
- **A run that loses the dictionary race** (fix 1) has to be run again; nothing is written for it, so this is safe.
- **Dashed dates as account numbers:** an account number written exactly like a date (2026-07-12) is no longer found by context. Add it to the dictionary and it is always found.
