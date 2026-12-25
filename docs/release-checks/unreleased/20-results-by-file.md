---
pr: 20
title: One tab per scrubbed file in the page's results
commits: [e2325b2, bcdc2ab, e66e00e, 1621e77, a1f9cde, b738c7d, 0714386, 5268cb0, 8c58759, cd5c67e]
areas: [scrubber/ui.py, scrubber/ui_static, README.md, CLAUDE.md]
resolves: []
---

## Verified before merge to dev
- Automated, on 8c58759: 1,543 tests pass on macOS with Python 3.12, 98.61% coverage. The 10 browser tests pass in Chrome.
- **Full numbers by default (cd5c67e):** the full suite passes on macOS with 98.61% coverage, and the 10 browser tests pass in Chrome. They cover the box ticked at the start, whatever `show_originals` says, and unticked.
- **Look-alikes:** two SSNs with the same last 4 digits, and two accounts with the same last 3, stay on separate rows. The page's data holds none of the full numbers when they are masked.
- **Large runs:** a made-up answer with 500 files, one with a 200-character name, two with equal names and one with HTML in its name. Every file has a tab and a row, the last tab and the warning are in view together, and the HTML shows as text.
- **Looks:** screenshots of a made-up run with failed, skipped, warned and clean files at 1200 and 600 pixels wide, and in dark mode.

## Check before merge to main
- [ ] **RC-20-01** · verify: manual · areas: page, results
  **What:** a real run of many files is easy to read.
  **How:** on the page, scrub copies of 20 or more real files, with a scanned PDF and a file of an unsupported type among them. Open the Overview and a few files.
  **Expected:** failed and skipped files are at the top of the Overview and say why. The warning shows on every tab. Repeated numbers are one row with the right count, and **more places** opens the rest.
- [ ] **RC-20-02** · verify: manual · areas: page, accessibility
  **What:** the tabs work with a screen reader.
  **How:** with VoiceOver or Narrator on, go to the list of results and move with the arrow keys, Home and End.
  **Expected:** it reads each file's name, its note (such as "2 replaced" or "failed") and whether the tab is selected.
- [ ] **RC-20-03** · verify: manual · areas: page, layout
  **What:** the results are readable in a narrow window and in dark mode.
  **How:** make the window about half as wide as the screen, then switch the system to dark mode.
  **Expected:** the list of files moves above the results and scrolls by itself. The page doesn't scroll sideways, and all text is easy to read.
- [ ] **RC-20-04** · verify: manual · areas: page, results
  **What:** the page shows full numbers unless you choose to mask them.
  **How:** open the page and scrub a file with an SSN and an account number that isn't in the dictionary. Then untick **Show original numbers in the results** and scrub it again.
  **Expected:** the box is ticked when the page opens, and both numbers show in full. The second time both are masked. Neither run's scrubbed copy holds the SSN. The command line still masks them.

## Known limits
- The page still lists at most 1,000 suspected numbers per group, then says how many more there are. The count on a file's tab includes the ones past that limit.
