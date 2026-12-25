---
pr: 22
title: Say in plain words why a Word or Excel file can't be read
commits: [734301f, 0637863]
areas: [scrubber/run.py, README.md]
resolves: []
---

## Verified before merge to dev
- Automated, on 0637863: the full test suite passes on macOS with Python 3.12, 99% coverage. It covers plain text, an empty file, the first bytes of an old or password-protected Office file, a file with one damaged part, and a damaged workbook embedded in a Word file.

## Check before merge to main
- [ ] **RC-22-01** · verify: manual · areas: word, excel, error messages
  **What:** a real password-protected file fails with advice that fits it.
  **How:** in Word and in Excel, save a made-up file with a password to open it. Scrub both on the page, then follow the message's advice and scrub again.
  **Expected:** both fail with "not a valid Word file" or "not a valid Excel file", naming a password as a possible cause; no copy is written. The copies saved without a password are scrubbed.
