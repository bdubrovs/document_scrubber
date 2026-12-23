---
pr: 15
title: Fixes found while testing the second release
commits: [973e695, 3ef33dd]
areas: [scrubber/ui_static/app.js, scrubber/dictionary.py, tests/test_ui_static.py, tests/test_lettered_accounts.py, docs/release-checks/]
resolves: [RC-9-04]
---

## Verified before merge to dev
- Automated: 915 tests pass on macOS with Python 3.12, 98% coverage (run in four parts, coverage combined). Both new tests fail without their fix.
- **Settings tab:** it now has a field for `with_letters`. Before, a bad value in the file gave "fix them below" with no field or message. Reproduced, then checked fixed, in the app's built-in browser (Chromium).
- **Speed:** a 20,000-row CSV plus a 5,000-row workbook full of codes with letters, with 10,000 accounts in the dictionary, went from 18 s to 5.4 s.

## Check before merge to main
- [ ] **RC-15-01** · verify: manual · areas: ui, settings
  **What:** the new field reads clearly to you.
  **How:** open Settings and look at "New account numbers with letters (AB1234567)".
  **Expected:** the four choices make sense without the README; the current one matches `settings.ini`.

## Interactions with unreleased PRs
- PR 14 (dev into main) should not merge before this one.
