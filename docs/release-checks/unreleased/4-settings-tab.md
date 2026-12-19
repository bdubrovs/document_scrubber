---
pr: 6
title: Settings tab on the browser page
commits: [219ad23, 96435ce]
areas: [scrubber/settings.py, scrubber/ui.py, scrubber/ui_static/index.html, scrubber/ui_static/app.js, scrubber/ui_static/app.css, README.md]
resolves: []
---

## Verified before merge to dev
- Automated: 762 tests, 97.8% line+branch coverage, with all non-loopback network access blocked.
  - **Saving:** only changed lines are rewritten (comments, inline comments, order and CRLF line ends kept); missing keys and sections are added; a value spanning two lines is replaced whole; nothing is written when nothing changed.
  - **Refusals:** bad values, min above max, line breaks (no slipping in an extra setting), unknown names, non-text values, and a value whose ` #` would read back as a comment. Each leaves the file byte-for-byte unchanged, with no temp copy left.
  - **Server:** the new endpoints need the secret and (for Save) the page's own Origin; Save gets 409 during a run; a file with a bad value still opens in the tab and can be fixed there.
- Tried by hand in the app's built-in browser (Chromium, macOS): the tab opens, a bad value (shortest number 2) is shown next to its field with focus moved there, a valid save changes exactly those lines in the file, and the Scrub tab picks up the new default mode.

## Check before merge to main
- [ ] **RC-4-01** · verify: manual · areas: ui, windows
  **What:** saving settings works on Windows.
  **How:** on Windows, run `python -m scrubber.ui`, open Settings, change the mode and the output folder, click Save, then scrub a .csv.
  **Expected:** "Saved 2 changes"; `settings.ini` keeps its comments and CRLF line ends; the run uses the new mode and output folder.
- [ ] **RC-4-02** · verify: manual · areas: ui, browsers
  **What:** the form works in a second browser and with the keyboard.
  **How:** in Firefox or Safari, move through the tabs with Tab and the arrow keys, change a setting, press Enter to save.
  **Expected:** the tabs switch, the save works, and an error is read out next to its field.
- [ ] **RC-4-03** · verify: manual · areas: ui, settings
  **What:** a broken settings file can be fixed from the page.
  **How:** with the page open, type `mode = fast` into `settings.ini` in a text editor, then open the Settings tab.
  **Expected:** the tab opens, shows the bad mode, and Save with a valid mode fixes the file; Scrub works again.
