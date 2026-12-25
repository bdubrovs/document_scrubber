---
pr: 17
title: Find the real header row, even below title rows
commits: [ab6084f, cc8f47b, 30add56, 1b600cc, 739bbad, 3969b86, 952963e, 22e264f, 9cd7ce1, 8912de9]
areas: [scrubber/tables.py, scrubber/detectors.py, scrubber/scrub.py, scrubber/handlers/csv_handler.py, scrubber/handlers/excel_handler.py, scrubber/handlers/word_handler.py, README.md]
resolves: []
---

## Verified before merge to dev
- Automated: 1024 tests pass on macOS with Python 3.12, 98% coverage (the 3 browser tests were skipped).
- **Titled files:** the command line scrubbed made-up CSV, Excel and Word files with title rows, in both account modes. Every account was replaced, the new dictionary rows were exactly those accounts, phones, dates, amounts, ZIP codes and order numbers were unchanged, and a second scrub changed nothing.
- **Empty rows inside a table:** the same for CSV and Excel files with a total, an "n/a" row or an "Account closed" row after the gap. Second tables of orders after a gap were left alone.
- **Second scrub:** 100,000 random made-up tables were scrubbed twice as CSV; none changed the second time.
- **Speed:** with the header in row 1, a 20,000-row CSV took 2.27 s before and after, and a 5,000-row workbook 1.29 s before and 1.30 s after (measured before the last code change).

## Check before merge to main
**Changed by PR 19:** RC-17-01, RC-17-02 and RC-17-04: only accounts in the dictionary are replaced; expect every new account to be listed instead, and no new dictionary row.

- [ ] **RC-17-01** · verify: manual · areas: csv, excel
  **What:** a real bank export with title rows above the table is scrubbed fully.
  **How:** scrub one, then compare it with the original.
  **Expected:** every account number is replaced, with letters too; no order number, date or amount changed.
- [ ] **RC-17-02** · verify: manual · areas: csv
  **What:** a real semicolon-separated CSV with title lines keeps its columns.
  **How:** scrub one and open the scrubbed copy in Excel.
  **Expected:** the columns are the same as in the original, and the account column is replaced. If both the titles and the amounts hold commas, new account numbers are only listed for review (see the README).
- [ ] **RC-17-03** · verify: manual · areas: speed
  **What:** large files are not noticeably slower.
  **How:** scrub a large real file with the released version and with this one.
  **Expected:** no noticeable difference.
- [ ] **RC-17-04** · verify: manual · areas: excel, dictionary
  **What:** a sheet with several tables adds only accounts to the dictionary.
  **How:** scrub a real sheet with an account table below title rows and another table, such as orders, under it. Look at the new rows in the dictionary.
  **Expected:** every new row is an account number. Known exceptions, listed in the README: no empty row between the tables, a total row directly above the second table's headings, or a column headed "Account Closed" where the account column was.
