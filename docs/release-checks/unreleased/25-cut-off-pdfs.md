---
pr: 25
title: Plain message for PDFs that were cut off early
commits: [280b7f8]
areas: [scrubber/handlers/pdf_handler.py, README.md]
resolves: []
---

## Verified before merge to dev
- Automated, on 280b7f8: the full test suite passes on macOS with Python 3.12, 99% coverage. The 37 browser tests were skipped there; the page has not changed.
- **The tests can fail:** the three new cut-off cases of `test_unreadable_pdf` fail against the old code.
- **Many cut points:** 16 made-up PDFs (1 or 5 pages, four ways of saving, with and without form fields, comments, links and metadata) were each cut at 121 lengths. Every file was either scrubbed or got the plain message, and as many were scrubbed as before.

## Check before merge to main
- [ ] **RC-25-01** · verify: manual · areas: pdf, error messages
  **What:** a real PDF that was cut off early fails with plain advice, and the whole one still works.
  **How:** export a PDF of several pages with made-up text from Word or Preview. Make a copy of its first quarter: `head -c <a quarter of its size in bytes> whole.pdf > cut.pdf`. Scrub both on the page.
  **Expected:** `whole.pdf` is scrubbed. `cut.pdf` fails with "not a valid PDF file. It may be empty or damaged. Download or export it again, and try again", and no copy of it is written.
