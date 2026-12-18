---
pr: 1
title: Offline SSN and account-number scrubber
commits: [a999751, 604eb6c, e7bd3c9, d66a30c, 557e43b, c2e9a59, 73589e9, d15136c, 2ddf9c6, ed329f3, 4631590, 61af8f2, 3b90aaa, d7148db, a6cde75, 51c683c, bf0ce86, ecafaef, c302750, 3196f42, 72135ce, 1475304, cb9d7e1, 8fc6c2b, 4f3c14e, c3b0909, 0395d0a, e67cf07, afd4981, 4edbd61, e6340cf]
areas: [scrubber/cli.py, scrubber/settings.py, scrubber/detectors.py, scrubber/dictionary.py, scrubber/scrub.py, scrubber/report.py, scrubber/safety.py, scrubber/handlers/csv_handler.py, scrubber/handlers/excel_handler.py, scrubber/handlers/word_handler.py, scrubber/handlers/office_zip.py, scrubber/handlers/pdf_handler.py, settings.example.ini, requirements.txt, requirements-dev.txt]
resolves: []
---

## Verified before merge to dev
- Automated: 567 tests, 97.9% line+branch coverage. Every test runs with network access blocked. Sample files are generated inside the tests, so no real data is committed.
  - **Formats:** round trips for CSV, .xlsx, .docx and .pdf.
  - **Safety:** fail-closed post-save checks; originals hashed before and after; masking in the report; path protection.
  - **Detection:** 300 seeded randomized detection cases. 5000 were run once while developing.
- Clean install of `requirements-dev.txt` with `--require-hashes` in a fresh venv, followed by a full test run.
- Internal review (correctness + deep security pass): 6 rounds, finished APPROVED with zero findings. Each finding was reproduced with real files through the real CLI.
- Fresh AI PR review: 10 code findings (dictionary rows hidden by a wrong stored sheet size, case-insensitive path clashes, joined numbers in file names, unchecked embedded objects, PDF field names, UTF-16 CSVs and more), all fixed with regression tests. Its re-check found one regression (dashed account numbers in file names) and two suggestions, also fixed.
- The `commits` list above covers every commit before this file's own last update; the PR's commit list is the full record.

## Check before merge to main
- [ ] **RC-1-01** · verify: manual · areas: excel, dictionary
  **What:** the real account dictionary is read, matched and extended correctly.
  **How:**
  1. Copy the real dictionary to a test folder and point `--dictionary` at the copy.
  2. Scrub a spreadsheet that has one known and one new account number.
  3. Open the copy in Excel.
  **Expected:** the known number has its existing ID. The new number has the next ID and was added at the bottom, as text with its leading zeros. A dated backup sits next to the copy.
- [ ] **RC-1-02** · verify: manual · areas: excel, google
  **What:** a Google Sheets export scrubs cleanly.
  **How:** in Google Sheets, choose File → Download → Microsoft Excel (.xlsx). Scrub the download, then open the output in Excel.
  **Expected:** no SSN or account number is left, the formatting looks the same, and no other values changed.
- [ ] **RC-1-03** · verify: manual · areas: word, google
  **What:** a Google Docs export and a real Word document scrub cleanly.
  **How:** in Google Docs, choose File → Download → Microsoft Word (.docx). Scrub the download, plus one real .docx that has tables, headers and tracked changes, then open each output in Word.
  **Expected:** each output opens without a repair prompt. No SSN or account number shows anywhere, including in Review → All Markup. The layout is unchanged.
- [ ] **RC-1-04** · verify: manual · areas: pdf
  **What:** a real text PDF is truly redacted.
  **How:** scrub a real statement PDF. In the output, select all text, copy it and paste it into a text editor.
  **Expected:** the pasted text contains no SSN or account number. The replacement text is visible where each number was.
- [ ] **RC-1-05** · verify: manual · areas: pdf
  **What:** scanned PDFs are not passed through.
  **How:** scrub a scanned (image-only) PDF.
  **Expected:** the report says SKIPPED: image-only PDF (needs OCR), and no copy appears in the output folder.
- [ ] **RC-1-06** · verify: manual · areas: cli
  **What:** the tool runs with no network connection.
  **How:** turn Wi-Fi off, then scrub a folder holding one file of each type.
  **Expected:** the run completes normally.
- [ ] **RC-1-07** · verify: manual · areas: dictionary
  **What:** an open dictionary is handled safely.
  **How:** open the dictionary in Excel, then run the tool.
  **Expected:** the run stops with "open in Excel", and nothing is written.

- [ ] **RC-1-08** · verify: manual · areas: dictionary
  **What:** a dictionary last saved by another tool (Google Sheets, LibreOffice) keeps every row.
  **How:** download the dictionary from Google Sheets as .xlsx, scrub a file with one new account number, then open the dictionary.
  **Expected:** every original row is unchanged and the new row is added after the last one.

## Interactions with unreleased PRs
- None. This is the first PR in the repository.

## Known gaps and accepted risks
- **Text inside pictures:** scanned pages, images in documents and PDF attachments are not read (no OCR). A warning names each one.
- **Word HTML/RTF chunks:** Word files with embedded HTML/RTF chunks fail as a whole rather than being scrubbed.
- **Account-number context:** a new account number must have context (a keyword, a list, or an account column header) or already be in the dictionary. An unlabelled, unknown account number is not detected, by design, to avoid scrubbing phone numbers, dates and amounts.
- **Short dictionary entries:** a dictionary number written with fewer than 6 digits (Excel often drops leading zeros) is replaced only where it has account context.
- **Excel charts:** openpyxl may drop charts from scrubbed workbooks.
- **PyMuPDF license:** PyMuPDF is AGPL-licensed, which is acceptable for internal use only.
