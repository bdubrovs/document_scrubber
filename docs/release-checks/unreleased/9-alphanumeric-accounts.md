---
pr: 9
title: Account numbers with letters (AB1234567)
commits: [7f95a32]
areas: [scrubber/detectors.py, scrubber/dictionary.py, scrubber/scrub.py, scrubber/safety.py, scrubber/settings.py, settings.example.ini, README.md]
resolves: []
---

Not opened as a PR yet: 9 is the next free PR number (PRs 7 and 8 are taken). If the PR gets another number, rename this file and its RC IDs to match.

Built on `platform/leading-zero-accounts` (PR 5), which adds `account_key()`; merge PR 5 first.

## Verified before merge to dev
- Automated: 820 tests, all passing, 98.06% line+branch coverage, with network access blocked.
  - **Dictionary entries with letters:** `KX-4455667` in the dictionary replaces `kx4455667` anywhere in free text, under every `with_letters` value (including `off`).
  - **Keys:** `ab-0123456`, `AB 0123456` and `AB0123456` are one account; `AB0123456` and `0123456` are two. Digits-only keys are unchanged.
  - **Policies:** for a new `AB1234567`, `off` never finds it; `column` replaces it only under an "Account Number" / "Acct No" / "Account #" header; `review` also lists it for review after "Account"; `keyword` replaces it after a keyword and continues lists.
  - **Not taken:** `Checking`, `SAVINGS2`, `COVID-19`, `Q3FY24`, `ACC004`, glued `ref_AB1234567`, too short or too long values, values after an exclude word. "Account ID", "Account Type" and "Account Holder" columns are never account-number columns.
  - **Second run:** a scrubbed `ACC003` is never scrubbed again; a new lettered number is saved to the dictionary with its letters (`ab7654321`).
  - **last3 mode:** `AB-1234567` becomes `**-****567`.
  - **Safety check:** after `AB1234567` is replaced, `ab-1234567` left in the output fails the check.
  - **CSV:** an `Account Number` column of `AB7654321` is replaced; the `Account ID` and `Account Type` columns next to it are left alone.

## Check before merge to main
- [ ] **RC-9-01** · verify: manual · areas: dictionary, excel
  **What:** a real dictionary with lettered numbers matches statements that write them differently.
  **How:** add a row `AB-0012345` → `ACC0xx` to a copy of the dictionary; scrub a statement that writes `ab0012345` in text and `AB 0012345` in a table.
  **Expected:** both become the same ID; no new dictionary row is added.
- [ ] **RC-9-02** · verify: manual · areas: review, report
  **What:** the default `review` setting lists lettered values after "Account" without replacing them.
  **How:** scrub a .docx with `Account reference AB7654321` in a paragraph, with default settings.
  **Expected:** the text is unchanged; the report lists `******321` under numbers to review.
- [ ] **RC-9-03** · verify: manual · areas: excel
  **What:** a real export with "Account Number", "Account ID" and "Account Type" columns.
  **How:** scrub a workbook where Account Number holds lettered values and Account ID holds existing `ACC` IDs.
  **Expected:** only the Account Number column changes; a second run over the output changes nothing.
- [ ] **RC-9-04** · verify: manual · areas: settings, ui
  **What:** the Settings tab (PR 6) has no field for `with_letters` yet.
  **How:** after PR 6 merges, add a `with_letters` choice field to its list in `app.js`, then change it on the page.
  **Expected:** `settings.ini` gets the new value and the next run uses it.
