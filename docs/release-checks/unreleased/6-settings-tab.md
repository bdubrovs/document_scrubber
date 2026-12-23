---
pr: 6
title: Settings tab on the browser page
commits: [219ad23, 96435ce, 42375b9, 29477bb]
areas: [scrubber/settings.py, scrubber/ui.py, scrubber/ui_static/index.html, scrubber/ui_static/app.js, scrubber/ui_static/app.css, README.md]
resolves: []
---

## Verified before merge to dev
- Automated: 762 tests, 97.8% line+branch coverage, with all non-loopback network access blocked.
  - **Saving:** only changed lines are rewritten (comments, inline comments, order and CRLF line ends kept); missing keys and sections are added; a value spanning two lines is replaced whole; nothing is written when nothing changed.
  - **Refusals:** bad values, min above max, line breaks (no slipping in an extra setting), unknown names, non-text values, and a value whose ` #` would read back as a comment. Each leaves the file byte-for-byte unchanged, with no temp copy left.
  - **Server:** the new endpoints need the secret and (for Save) the page's own Origin; Save gets 409 during a run; a file with a bad value still opens in the tab and can be fixed there.
- Tried by hand in the app's built-in browser (Chromium, macOS): the tab opens, a bad value (shortest number 2) is shown next to its field with focus moved there, a valid save changes exactly those lines in the file, and the Scrub tab picks up the new default mode.

- Updated for PR 7 (new IDs are always `ACCT1`, `ACCT2` ...). PR 7's branch is merged in here, and 809 tests pass with 97.91% coverage.
  - The "New ID prefix" and "New ID digits" fields are gone from the tab, and the mode option reads "(ACCT1)".
  - The page refuses those two names as unknown settings.
  - A `settings.ini` that still has the retired lines opens in the tab. A save changes only the edited line and keeps the retired ones (new test `test_retired_id_settings_kept_by_the_page`).
  - Tried by hand in the app's built-in browser with such a file: the tab opened without the ID fields, and switching the mode saved exactly that one line.
  - The merge dropped PR 6's `import re` from `settings.py` (PR 7 had removed it as unused). It is restored here.
- Fixed after the PR review (29477bb): Save sends only the fields changed on the page, so edits made to `settings.ini` in a text editor while the tab is open are kept. 811 tests pass with 97.91% coverage.
  - Tried by hand in the app's built-in browser (Chromium, macOS): with the tab open, a word was added to `keywords` in the file, then "Show full original numbers" was saved from the page. Both changes were in the file.
  - Unsaved changes stay when switching tabs, and **Discard changes** still works.

## Check before merge to main
- [ ] **RC-6-01** · verify: manual · areas: ui, windows
  **What:** saving settings works on Windows.
  **How:** on Windows, run `python -m scrubber.ui`, open Settings, change the mode and the output folder, click Save, then scrub a .csv.
  **Expected:** "Saved 2 changes"; `settings.ini` keeps its comments and CRLF line ends; the run uses the new mode and output folder.
- [ ] **RC-6-02** · verify: manual · areas: ui, browsers
  **What:** the form works in a second browser and with the keyboard.
  **How:** in Firefox or Safari, move through the tabs with Tab and the arrow keys, change a setting, press Enter to save.
  **Expected:** the tabs switch, the save works, and an error is read out next to its field.
- [x] **RC-6-03** · verify: done 2026-12-23 on macOS with made-up data (see 14-release-dev-to-main.md) · areas: ui, settings
  **What:** a broken settings file can be fixed from the page.
  **How:** with the page open, type `mode = fast` into `settings.ini` in a text editor, then open the Settings tab.
  **Expected:** the tab opens, shows the bad mode, and Save with a valid mode fixes the file; Scrub works again.

## Interactions with unreleased PRs
- **PR 7 (`platform/acct-id-format`):** this PR now includes PR 7's commits and depends on its `_RETIRED` settings. Merge PR 7 into `dev` first; this PR's diff then shrinks back to the Settings tab alone.
- **PR 4 (`platform/dictionary-template`):** it also includes PR 7. Both PRs touch `README.md`, so check the merge keeps both changes.
- **PR 12 (Quit button removed):** now in `dev` and merged in here. It conflicted in `scrubber/ui.py`, `scrubber/ui_static/app.js`, `tests/test_ui.py` and `tests/test_ui_static.py`. The Settings tab is kept and everything about Quit is gone.
  - After the merge, 813 tests pass (macOS, Python 3.12) with 98% coverage.
  - Tried by hand in the app's built-in browser (Chromium, macOS) with made-up data: a bad value was refused next to its field, a valid save changed only that line, a .csv was scrubbed, and there was no Quit button.
