---
pr: 7
title: New dictionary IDs are always ACCT1, ACCT2 ...
commits: [9255a28, e8f06f7, f853046]
areas: [scrubber/dictionary.py, scrubber/settings.py, scrubber/run.py, scrubber/scrub.py, scrubber/ui_static/index.html, settings.example.ini, README.md, tests/]
resolves: []
---

## Verified before merge to dev
- Automated: 785 tests pass with 98.07% line+branch coverage, after merging `dev` (PR 5).
  - Tests moved to the new format: the shared sample dictionary is now `ACCT1`–`ACCT3`, and expected new IDs are `ACCT4` and on.
  - New tests in `tests/test_dictionary.py` cover these cases:
    - An empty dictionary starts at `ACCT1`.
    - A dictionary with only other names (`ACC001`, `CUST-17`, `SPECIAL`) still gets `ACCT1`, and the other rows are kept as they are.
    - Numbering follows the highest `ACCT` number, even when the last row is another name.
    - Hand-typed `acct12`, `ACCT007`, `ACCT0005` and `Acct0099` count by their number.
    - New IDs are never padded: `ACCT9`, `ACCT10`, `ACCT11`.
  - New test in `tests/test_settings.py`: a `settings.ini` that still has `new_id_prefix` / `new_id_digits` loads, even with a value the old check refused (`9AB`).
- Tried by hand with the command line. The dictionary held `ACC001`, `CUST-17` and `ACCT0008`, and `settings.ini` still said `new_id_prefix = ACC`.
  - The known number became `ACC001`.
  - Three new numbers became `ACCT9`, `ACCT10` and `ACCT11`, and were appended as rows.
  - A second scrub of the output changed nothing and added no rows.

## Check before merge to main
**Changed by PR 19:** RC-7-01 and RC-7-02: new accounts no longer get an ID in the file or a dictionary row; expect them to stay readable and be listed in `accounts.suspected.xlsx` with the suggested IDs `ACCT1` and `ACCT2`. The ID is used once you copy the row into the dictionary.

- [ ] **RC-7-01** · verify: manual · areas: dictionary, excel
  **What:** a real dictionary with older IDs gets plain `ACCT<n>` IDs for new accounts.
  **How:** copy the real `accounts.xlsx` (it uses `ACC###` IDs) to a test folder. Scrub a file that holds one known account and two new labelled account numbers, using `--dictionary` with the copy and the real `settings.ini`.
  **Expected:**
  - The run starts with no settings error.
  - The known account keeps its `ACC###` ID.
  - The new accounts get `ACCT1` and `ACCT2` (or follow the highest `ACCT` number already in the copy), with no leading zeros.
  - Opened in Excel, the new rows sit below the old ones, with leading zeros intact.
- [x] **RC-7-02** · verify: done 2026-12-23 on macOS with made-up data (see 14-release-dev-to-main.md) · areas: dictionary, rescrub
  **What:** scrubbed output with ACCT IDs is left alone when scrubbed again.
  **How:** scrub the RC-7-01 output folder a second time with the same dictionary.
  **Expected:** no new dictionary rows, and `ACCT1` / `ACCT2` stay unchanged in the files.

## Interactions with unreleased PRs
- **PR 4 (`platform/dictionary-template`):** its test `test_template_loads_empty_and_filled` expects `ACC001` and `ACC003`. After both PRs merge, the expected IDs become `ACCT1` and `ACCT3`. Its README and RC-4-01 text mention `ACC001` too.
- **PR 6 (`platform/settings-tab`):** the Settings tab lists `new_id_prefix` and `new_id_digits`. This PR removes those fields from `Settings`, so the tab must drop both rows, or the tab breaks. Old files that still hold the keys keep loading (they are now accepted and ignored).
- **PR 5 (`platform/leading-zero-accounts`)** is merged into `dev` and merged into this branch. Its new tests now expect `ACCT` IDs.
- **The alphanumeric-accounts work (not yet a PR; its release checks are numbered 9):** it changes `scrubber/dictionary.py`. The alphanumeric work's new `is_id()` uses `_ID_PATTERN` and `self._id_prefix`, and this PR removes both. After the merge, it should use `_ACCT_ID.match(text)` (plus its check against the file's own IDs) instead.

## Known gaps and accepted risks
- **Retired settings are silent:** a `settings.ini` that sets `new_id_prefix` gets no warning that the value is ignored. The README says so. This choice keeps older files loading with no change.
- **Rescrubbing at very large counts:** once IDs reach 6 digits (`ACCT100000`), "acct" plus 6 digits could be read as a labelled account number on a second scrub. That needs 100,000 accounts, so it is accepted for now. The alphanumeric work's `is_id()` also covers it.
