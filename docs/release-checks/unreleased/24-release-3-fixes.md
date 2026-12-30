---
pr: 24
title: Long paths on narrow pages, read-only folders and unreadable PDFs
commits: [50e9121, 76bff30]
areas: [scrubber/ui_static/app.css, scrubber/dictionary.py, scrubber/handlers/pdf_handler.py, scrubber/run.py, README.md]
resolves: []
---

## Verified before merge to dev
- Automated, on 76bff30: the full test suite passes on macOS with Python 3.12, 99% coverage. The 37 browser tests pass in Chrome on 50e9121; the page has not changed since.
- **The tests can fail:** the six test cases added in 50e9121 fail against the old code.
- **Real files on macOS:** the dictionary message was checked in a real read-only folder, and the permission message on a real PDF without read permission.

## Check before merge to main
- [ ] **RC-24-01** · verify: manual · areas: pdf, error messages
  **What:** a real password-protected PDF fails with advice that works.
  **How:** save a made-up PDF with a password to open it, from Preview or Acrobat. Scrub it on the page, then follow the message's advice and scrub again.
  **Expected:** the first run says the PDF is password-protected and writes no copy. The copy saved without a password is scrubbed.
- [ ] **RC-24-02** · verify: manual · areas: dictionary, windows, error messages
  **What:** a dictionary in a folder you can't save in is explained on Windows.
  **How:** on Windows, put a copy of the dictionary in a folder where your account may read but not write (Properties, Security). Set it on the Settings tab and add an account on the Dictionary tab.
  **Expected:** the message says the folder is read-only or you don't have permission to save in it. The dictionary is unchanged.
- [ ] **RC-24-03** · verify: manual · areas: page
  **What:** a long output folder wraps in Safari.
  **How:** set an output folder with a long name without spaces, scrub a file, and make the Safari window as narrow as it goes.
  **Expected:** the path wraps and the page doesn't scroll sideways.
