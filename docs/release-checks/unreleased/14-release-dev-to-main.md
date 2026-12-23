---
pr: 14
title: "Release: dev into main (settings tab, ACCT IDs, lettered accounts, dictionary template)"
commits: [03ff651, 973e695, 3ef33dd]
areas: [scrubber/, tests/, accounts.template.xlsx, README.md, .github/workflows/]
resolves: [RC-5-02, RC-6-03, RC-7-02, RC-9-02, RC-9-04, RC-12-02]
---

# Release testing: dev into main

Tested on 2026-12-23: dev at 03ff651 (PRs 4 to 10, 12 and 13 together), then
again with the two fixes in PR 15. macOS, Python 3.12, made-up numbers only.

## Summary
- **Result:** no missed or damaged numbers found. Merge PR 15 into `dev` first, wait for CI on dev's new latest commit, and do or waive the checks under "Check before merge to main".
- **Problems found:** 2, both only visible with the PRs combined, both fixed in PR 15.
- **Not covered here:** Microsoft Excel, Google Sheets, a Windows desktop, a non-Chromium browser and real files.

## Problems found and fixed (PR 15)
| Severity | Problem | Fix |
|---|---|---|
| Medium | The Settings tab had no field for `with_letters`. A bad value in the file was reported as "fix them below", with nothing below to fix. | Field added. A test now compares the tab with every known setting. |
| Low | Each code with letters searched every ID in the dictionary, so large files slowed down as it grew. | Direct lookup: 18 s became 5.4 s on the large test. |

## Verified before merge to main

### Automated
- Clean install with `--require-hashes`: 913 tests passed on dev at 03ff651 (98.20% coverage); 915 with PR 15 (98%).
- The end-to-end corpus with 32 new random seeds: 5 tests each, 160 runs, no failures (before PR 15).

### Compared with what is on main
- **Same detection:** 20,000 random texts without lettered numbers gave exactly the same findings on `main` and `dev`. In 20,000 with them, nothing `main` finds was lost.
- **Upgrade:** files scrubbed by `main`, then new files by `dev` with the same dictionary and the `settings.ini` that `main` creates. Old IDs were reused, and new ones started at `ACCT1`.
- **Random mixed texts:** 36,000, in both modes and all four `with_letters` values. No SSN was left. The post-save check never refused a file in dictionary mode.
- **Speed:** 25,000 account numbers without letters took 6.3 s (4.1 s on `main`), measured once, before PR 15.

### Release checks, through the real command line with macOS blocking all network
29 checks passed, before and after PR 15.

| Check | Result |
|---|---|
| RC-4-01, RC-4-02 | Passed with files made by openpyxl. Excel and Google Sheets not tried. |
| RC-5-01 | Passed with a made-up statement (.docx, .pdf) and a number stored without zeros |
| RC-5-02 | **Done:** refused, nothing written for it, the other file scrubbed |
| RC-7-01 | Passed with a made-up dictionary of `ACC###` IDs and main's settings file |
| RC-7-02 | **Done** |
| RC-9-01 | Passed in .docx, .pdf and .xlsx |
| RC-9-02 | **Done** |
| RC-9-03 | Passed with a made-up export; dates, balances and phones unchanged |
| Also | Broken file fails alone; originals byte-identical; notes, duplicates and half-filled rows in the dictionary stop the run; so does an Excel lock file |

### The page, in the app's built-in browser (Chromium)
| Check | Result |
|---|---|
| RC-12-02 | **Done:** add, remove, scrub, download; no Quit button; no console errors |
| RC-12-01 | On macOS only: an interrupt stops it cleanly and leaves no copies |
| RC-6-01 | On macOS only, with a Windows-style file: comments and CRLF kept, only the changed line written |
| RC-6-02 | In Chromium only: arrow key switches tabs, Enter saves, focus moves to the bad field |
| RC-6-03, RC-9-04 | **Done** with PR 15 |
| Edits made elsewhere | Kept when the page saves |
| Security | Missing or wrong secret, wrong host, save from another site: 403. Old download link: 404. Not reachable on the LAN address. |

## Check before merge to main
Still open, because they need your files, Office, Google, Windows or another browser:
- [ ] **RC-4-01, RC-7-01, RC-9-01** dictionary opened and edited in real Excel
- [ ] **RC-4-02** the template through Google Sheets
- [ ] **RC-5-01, RC-9-03** a real statement and a real export
- [ ] **RC-6-01, RC-12-01** Settings and Ctrl+C on Windows
- [ ] **RC-6-02** a second browser (Safari or Firefox)
- [ ] **RC-13-01** Windows and macOS checks both pass on dev's latest commit
- [ ] **RC-15-01** the new settings field reads clearly

RC-13-02 can only be checked after the merge.

## Known gaps and accepted risks
- **Waived earlier, still not tested:** the 10 checks waived on 2026-12-19 (see 3-release-dev-to-main.md).
- **Second scrub, digits only:** in "account 123-45-6789 87654321" the SSN hides the word "account" from the second number. The first run lists that number for review and a second run replaces it. Same on `main` (33 of 8,000 random texts on both).
- **Very long alternating lists:** one text listing hundreds of accounts that alternate with and without letters is slow (200 take 0.15 s, 800 took 28 s). Not expected in real files.
