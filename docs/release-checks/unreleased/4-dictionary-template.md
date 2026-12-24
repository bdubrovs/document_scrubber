---
pr: 4
title: Account dictionary template to fill in with known accounts
commits: [2a59f45, f804b9a]
areas: [accounts.template.xlsx, README.md, settings.example.ini, tests/test_dictionary.py]
resolves: []
---

## Verified before merge to dev
- Automated: full suite passes with coverage above the 90% gate. A new test, `test_template_loads_empty_and_filled`, copies the shipped template and checks three things:
  - It loads as an empty dictionary, and the first account found gets `ACCT1`.
  - Its Account Number column is formatted as text.
  - Once two known rows are typed in, they are used, and a new account is appended after them as `ACCT3`.
  - Its "How to fill in" sheet shows the `ACCT1` style and never the old `ACC001` style.
- Updated for PR 7 (new IDs are always `ACCT1`, `ACCT2` ...). PR 7's branch is merged in here, and the template's help text, the README line and this test now use `ACCT` IDs. 786 tests pass, with 98.11% coverage.
- The template holds no account data: it has the header row only, plus a "How to fill in" sheet that the scrubber ignores (it reads only the first sheet).
- The README's copy command creates `data/` when it's missing and leaves an existing dictionary alone (`cp -n`); both cases were run by hand on macOS.
- No code changed. `scrubber/dictionary.py` reads the template exactly as it reads any dictionary.

## Check before merge to main
**Changed by PR 19:** RC-4-01: the new number is no longer replaced or added; expect it to stay readable and be listed, and the dictionary to be unchanged.

- [ ] **RC-4-01** · verify: manual · areas: dictionary, excel
  **What:** the template fills in and works as a real dictionary in Excel.
  **How:**
  1. Copy `accounts.template.xlsx` to a test folder as `accounts.xlsx`.
  2. Open it in Excel and type two known accounts, one with leading zeros (`000012345`, `ACCT1`).
  3. Save, close Excel, and scrub a file that holds that number and one new labelled account number, with `--dictionary` pointing at the copy.
  **Expected:**
  - Excel keeps the leading zeros as typed, with no green "number stored as text" fix applied.
  - The known number becomes `ACCT1`.
  - The new number gets the next ID and is added right after the typed rows.
- [ ] **RC-4-02** · verify: manual · areas: dictionary, google
  **What:** the template survives a trip through Google Sheets.
  **How:** upload the template to Google Sheets, fill in two rows, download it as .xlsx, and use it as the dictionary for one scrub.
  **Expected:** the run loads it without errors and uses the typed IDs.

## Interactions with unreleased PRs
- **PR 7 (`platform/acct-id-format`):** this PR now includes PR 7's commits and expects its `ACCT` IDs. Merge PR 7 into `dev` first; this PR's diff then shrinks back to the template alone.
- `platform/settings-tab` is in progress and touches `scrubber/settings.py` and the page. It may also touch `settings.example.ini`, where this PR adds one comment line under `[paths]`. If both change that file, check the merge keeps both.

## Known gaps and accepted risks
- **Pre-formatted rows:** only rows 2–1000 are formatted as text. Accounts typed below row 1000 can lose leading zeros in Excel. Matching ignores leading zeros, so the scrubber still finds them.
- **Binary file in git:** the template is an .xlsx, so diffs of it can't be reviewed line by line. The test checks what matters about its content.
