---
pr: 12
title: Quit button removed from the browser page
commits: [8d715d6, 2627443, 27be152]
areas: [scrubber/ui.py, scrubber/ui_static/index.html, scrubber/ui_static/app.js, scrubber/ui_static/app.css, README.md]
resolves: []
---

## Verified before merge to dev
- Automated: 787 tests, all passing, 98.10% line+branch coverage (macOS, Python 3.9), with network access blocked.
  - **Quit is gone:** no page file mentions it; `POST /api/quit` with the right secret answers 404 and the server keeps working.
  - **Stopping:** a real interrupt ends the real program with exit code 0 and "Scrubber page stopped.", leaving no uploaded copies or work folders. Stopping waits for a run in progress, then refuses new work.
  - **Windows:** a test can't send Ctrl+C to one child process there, so it sends Ctrl+Break, set to act the same way. That path runs only in the Windows CI jobs, not locally.
- Mutation checks: keeping uploads on stop, restoring the endpoint, restoring the button and dropping the "how to stop" message were each caught by a test.
- Internal review with a security pass: APPROVED with zero findings.
- Tried in the desktop app's browser on macOS with made-up data: added two files, removed one, scrubbed, fetched the download; no Quit button and no console errors.

## Check before merge to main
- [ ] **RC-12-01** · verify: manual · areas: ui, windows
  **What:** Ctrl+C stops the page in a real Windows terminal.
  **How:** on Windows, run `python -m scrubber.ui`, scrub a made-up .csv, then press Ctrl+C in the terminal.
  **Expected:** it prints "Scrubber page stopped."; `%TEMP%` has no `document-scrubber-uploads-*` folder and the output folder has no `.scrubbing-*` folder.
- [x] **RC-12-02** · verify: done 2026-12-23 on macOS with made-up data (see 14-release-dev-to-main.md) · areas: ui, browsers
  **What:** the page works without the button.
  **How:** open the page, add two files, remove one, click Scrub, download the result.
  **Expected:** there is no Quit button and the heading looks normal; Remove, Scrub and the download work; the browser console shows no errors.

## Known gaps and accepted risks
- Closing the terminal window during an upload or run can leave uploaded copies in the system temp folder until a page start at least 5 minutes later. This was already so, but Ctrl+C is now the only clean way to stop.
- Closing the browser tab doesn't stop the server.

## Interactions with unreleased PRs
- PR 6 (Settings tab) conflicts in `scrubber/ui.py`, `scrubber/ui_static/app.js`, `tests/test_ui.py` and `tests/test_ui_static.py`. Keep its additions and drop everything about Quit: `api()` keeps `error.problems` but not `error.status`, and the routes and test lists keep the settings entries without quit.
- PR 11 (one check on pull requests) moves the Windows and macOS tests to after the merge. If it merges first, watch the all-systems run on `dev`.
