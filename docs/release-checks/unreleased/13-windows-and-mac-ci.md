---
pr: 13
title: Run the tests on Windows and macOS
commits: [f72dd2a, 246fb7d]
areas: [.github/workflows/tests.yml, README.md, CLAUDE.md]
resolves: []
---

## Verified before merge to dev
- The workflow file parses as YAML and lists only `windows-latest` and `macos-latest`, with Python 3.9 and 3.12.
- No scrubber code or tests changed.

## Check before merge to main
- [ ] **RC-13-01** · verify: manual · areas: ci
  **What:** only the Windows and macOS checks run.
  **How:** open the dev -> main pull request and look at its checks.
  **Expected:** `windows-latest` and `macos-latest`, each with Python 3.9 and 3.12, are listed for dev's latest commit and all four pass; there are no Linux checks.

## Known gaps and accepted risks
- **Linux is not tested by CI:** a problem on only Linux shows up only when someone runs the tests there. Accepted by the owner.
- **macOS checks can fail without running:** GitHub sometimes has no Mac free and gives up after about 15 minutes ("The job was not acquired by Runner"). Use "Re-run failed jobs" on the run's page.
