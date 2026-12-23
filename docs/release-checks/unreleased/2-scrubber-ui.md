---
pr: 2
title: Local browser page for the scrubber, plus a list of long numbers to review
commits: [3ca1a7f, 5843f4b, 6a6beae, e0aa4a3, fa6644b, dd95922, 187e5a7, f0e629b, ca21883, d263e02, e5493ca, 97313a1, 45647e8, 4f3bcce, 22a59c7]
areas: [scrubber/ui.py, scrubber/ui_static/index.html, scrubber/ui_static/app.css, scrubber/ui_static/app.js, scrubber/run.py, scrubber/cli.py, scrubber/detectors.py, scrubber/scrub.py, scrubber/report.py, scrubber/settings.py, settings.example.ini, README.md]
resolves: []
---

## Verified before merge to dev
- Automated: 693 tests, 97.9% line+branch coverage, with all non-loopback network access blocked. The server tests run a real server on 127.0.0.1.
  - **Security checks:** secret token, Host, Origin, Content-Length, batches, Quit and Ctrl+C during runs, stalled uploads, file names, crash leftovers, cleaned errors.
  - **Page script:** a static check that nothing comes from outside and no unsafe DOM calls are used.
- Internal review with a deep security pass: 4 rounds, finished APPROVED with zero findings. Probes ran against a real server on macOS. One mutation check confirmed that the cleaned-error test catches a raw message.
- Fresh AI PR review: 8 findings, all fixed with tests. The main ones: uploads moved out of the output folder into the private system temp folder, download links tied to their run, and failed uploads drop their batch. Its re-check approved; it raised one low finding (a refused upload kept the batch's earlier copies) and two nits, all fixed in 22a59c7.
- Tried by hand in Chrome on macOS:
  - a run, download, review list, dark mode and Quit;
  - curl refusals for a missing or wrong secret, a bad Host and a bad Origin;
  - `lsof` showed a listener on 127.0.0.1 only.
- The `commits` list above covers every commit before this file's own last update; the PR's commit list is the full record.

## Check before merge to main
> **Changed by PR 12:** the page no longer has a Quit button. Where a check below says Quit, press Ctrl+C in the terminal instead.

- [x] **RC-2-01** · verify: **WAIVED by the owner 2026-12-19, not tested** · areas: ui, windows
  **What:** the page works on Windows.
  **How:** on Windows, run `python -m scrubber.ui`. Scrub a .csv, a .xlsx, a .docx and a .pdf, download each, then click Quit.
  **Expected:**
  - The browser opens by itself.
  - All four files scrub and download.
  - After Quit, the output folder has no `.scrubbing-*` folder, and `%TEMP%` has no `document-scrubber-uploads-*` folder.
  - Nothing but the scrubbed files appears in the output folder during a run (uploads go to `%TEMP%`).
- [x] **RC-2-02** · verify: **WAIVED by the owner 2026-12-19, not tested** · areas: ui, linux
  **What:** the page works on Linux.
  **How:** repeat RC-2-01 on a Linux desktop.
  **Expected:** the same as RC-2-01.
- [x] **RC-2-03** · verify: **WAIVED by the owner 2026-12-19, not tested** · areas: ui, browsers
  **What:** the page works in a second browser.
  **How:** set Firefox, Safari or Edge as the default browser, then repeat a run, a download and Quit.
  **Expected:** no errors on the page, and the downloads open.
- [x] **RC-2-04** · verify: done 2026-12-19 on macOS (see 3-release-dev-to-main.md) · areas: ui, security
  **What:** another computer can't reach the page.
  **How:** while the page runs, open `http://<this computer's LAN address>:<port>/?t=<secret>` from another device on the same network.
  **Expected:** the connection is refused; the page isn't reachable.
- [x] **RC-2-05** · verify: done 2026-12-19 on macOS (see 3-release-dev-to-main.md) · areas: ui, security
  **What:** a tampered secret is refused.
  **How:** change one character of `t=` in the address bar and reload.
  **Expected:** "Forbidden", and nothing else is shown.
- [x] **RC-2-06** · verify: **WAIVED by the owner 2026-12-19, not tested** · areas: review list
  **What:** the review list is useful on a real document.
  **How:** scrub a real statement that has reference, invoice or unlabelled account numbers.
  **Expected:** unlabelled long numbers are listed under "Long numbers left unchanged"; phone numbers and dates aren't. Add any real account numbers to the dictionary and run again.
- [x] **RC-2-07** · verify: done 2026-12-19 on macOS (see 3-release-dev-to-main.md) · areas: ui, crash cleanup
  **What:** a crash leaves no copies behind for long.
  **How:** start the page and upload files, but close the terminal window before clicking Scrub. Wait more than 5 minutes, then start the page again.
  **Expected:** the old `document-scrubber-uploads-*` folder is gone from the system temp folder (`%TEMP%` on Windows, `$TMPDIR` on macOS, `/tmp` on Linux).

## Known gaps and accepted risks
- **Waived release checks:** the owner waived RC-2-01, RC-2-02, RC-2-03, RC-2-06 on 2026-12-19, after the merge to main (#3). They were not run, so the tool has not been tried on real files, in Microsoft Office, with Google exports, on Windows or Linux desktops, or in a non-Chromium browser. Automated tests cover these areas with made-up files only.
