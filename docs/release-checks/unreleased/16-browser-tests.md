---
pr: 16
title: Browser tests for the page, on Windows
commits: [8d9c40c, 7918bd1]
areas: [tests/test_browser.py, tests/test_end_to_end.py, tests/test_ui_static.py, requirements-browser.txt, .github/workflows/tests.yml, README.md]
resolves: []
---

## Verified before merge to dev
- The browser tests pass in Chrome on macOS. Four deliberate breakages (download link, focus on a bad field, unclean stop, missing `with_letters` field) were each caught.
- pip finds every pinned library, checksums included, for Python 3.12 on Windows and macOS.
- No scrubber code changed. The normal suite skips the browser tests.

## Check before merge to main
- [ ] **RC-16-01** · verify: manual · areas: ci, ui, windows, browsers
  **What:** the page works in Edge, Firefox and WebKit on Windows.
  **How:** open the dev -> main pull request and look at "browsers on windows-latest".
  **Expected:** it passes with 9 tests and none skipped. That covers RC-6-01 and RC-12-01, and RC-6-02 except for errors being read aloud.

## Known gaps and accepted risks
- **WebKit is not exactly Safari**, and it runs on Windows here, because GitHub is often short of Macs.
- **Playwright's Firefox and WebKit** are chosen by its pinned version, but we don't check their checksums. They are only used on GitHub's machine.
- **Screen readers** are not tested; only the attributes they use are.
