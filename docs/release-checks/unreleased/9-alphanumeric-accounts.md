---
pr: 9
title: Account numbers with letters (AB1234567)
commits: [7f95a32, 94a4370, 7c110cc, 53df1c7]
areas: [scrubber/detectors.py, scrubber/dictionary.py, scrubber/scrub.py, scrubber/safety.py, scrubber/settings.py, settings.example.ini, README.md]
resolves: []
---

Built on PR 5 (merged) and PR 7 (`platform/acct-id-format`, new IDs are always `ACCT1`, `ACCT2` ...). PR 7's branch is merged in here, so merge PR 7 into `dev` first.

## Verified before merge to dev
- Automated: 820 tests, all passing, 98.06% line+branch coverage, with network access blocked.
  - **Dictionary entries with letters:** `KX-4455667` in the dictionary replaces `kx4455667` anywhere in free text, under every `with_letters` value (including `off`).
  - **Keys:** `ab-0123456`, `AB 0123456` and `AB0123456` are one account; `AB0123456` and `0123456` are two. Digits-only keys are unchanged.
  - **Policies:** for a new `AB1234567`, `off` never finds it; `column` replaces it only under an "Account Number" / "Acct No" / "Account #" header; `review` also lists it for review after "Account"; `keyword` replaces it after a keyword and continues lists.
  - **Not taken:** `Checking`, `SAVINGS2`, `COVID-19`, `Q3FY24`, our IDs (`ACCT4`, `acct0042`), glued `ref_AB1234567`, too short or too long values, values after an exclude word. "Account ID", "Account Type" and "Account Holder" columns are never account-number columns.
  - **Second run:** a scrubbed `ACCT3` is never scrubbed again; a new lettered number is saved to the dictionary with its letters (`ab7654321`).
  - **Older-style IDs:** IDs already in the dictionary in another style (`ACC001`, `CUST17`) are never taken for new lettered numbers, even after "Account" or in an Account Number column.
  - **last3 mode:** `AB-1234567` becomes `**-****567`.
  - **Safety check:** after `AB1234567` is replaced, `ab-1234567` left in the output fails the check.
  - **CSV:** an `Account Number` column of `AB7654321` is replaced; the `Account ID` and `Account Type` columns next to it are left alone.

- Updated for PR 7: `is_id()` now means one of the file's own IDs, or the `ACCT<n>` shape in any case or padding (`looks_like_new_id()`). Last-3-digits mode uses the same shape check in place of the retired `new_id_prefix` setting.
- 828 tests pass with 98.14% coverage after the merge.
- Tried by hand with the command line. The dictionary held `ACC001` and `KX-4455667` → `ACCT0005`, and `settings.ini` still had the retired ID lines.
  - New lettered numbers in an Account Number column got `ACCT6` and `ACCT7`.
  - `kx4455667` in a note became `ACCT0005`.
  - IDs in the Account ID column were left alone.
  - A second scrub of the output changed nothing.
- Fixed after the PR review (7c110cc). 872 tests pass with 98.20% coverage.
  - **Spaces:** a dictionary entry `KX-4455667` also replaces `KX 4455667` and `kx 4455 667`; the post-save check reads them the same way.
  - **Notes in the dictionary:** an Account Number cell such as `12345678 (closed)` stops the run and names the row.
  - **Lists:** in `Accounts: 12345678, AB1234567 and CD7654321`, every value with letters is listed (`review`) or replaced (`keyword`).
  - **Dates:** `15-Jan-2024`, `15JAN2024` or `2024-01-15T10:30` are never new account numbers.
  - **Longer codes:** `CAB1234567` and `AB1234567X` no longer block a file in which `AB1234567` was replaced. Also tried by hand with an Excel file.
- Mixed lists (53df1c7): in `Accounts: AB1234567, 12345678`, the digits-only number is now replaced under every `with_letters` value. Not when an exclude word, a sentence break or only a space comes between them. 885 tests pass with 98.21% coverage.

## Check before merge to main
**Changed by PR 19:** RC-9-03: only values in the dictionary are replaced; expect new ones with letters to stay readable and be listed as likely accounts. RC-9-02: the list is now called "Suspected account numbers".

- [ ] **RC-9-01** · verify: manual · areas: dictionary, excel
  **What:** a real dictionary with lettered numbers matches statements that write them differently.
  **How:** add a row `AB-0012345` → `ACCT<n>` to a copy of the dictionary; scrub a statement that writes `ab0012345` in text and `AB 0012345` in a table.
  **Expected:** both become the same ID; no new dictionary row is added.
- [x] **RC-9-02** · verify: done 2026-12-23 on macOS with made-up data (see 14-release-dev-to-main.md) · areas: review, report
  **What:** the default `review` setting lists lettered values after "Account" without replacing them.
  **How:** scrub a .docx with `Account reference AB7654321` in a paragraph, with default settings.
  **Expected:** the text is unchanged; the report lists `******321` under numbers to review.
- [ ] **RC-9-03** · verify: manual · areas: excel
  **What:** a real export with "Account Number", "Account ID" and "Account Type" columns.
  **How:** scrub a workbook where Account Number holds lettered values and Account ID holds existing `ACCT` IDs and older `ACC###` IDs.
  **Expected:** only the Account Number column changes; a second run over the output changes nothing.
- [x] **RC-9-04** · verify: done 2026-12-23 on macOS with made-up data (see 14-release-dev-to-main.md) · areas: settings, ui
  **What:** the Settings tab can change `with_letters` (field added by PR 15).
  **How:** change "New account numbers with letters" on the Settings tab and save.
  **Expected:** `settings.ini` gets the new value and the next run uses it.
