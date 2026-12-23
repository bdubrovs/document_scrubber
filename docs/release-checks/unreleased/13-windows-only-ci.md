---
pr: 13
title: Run the tests on Windows only
commits: [f72dd2a]
areas: [.github/workflows/tests.yml, README.md, CLAUDE.md]
resolves: []
---

## Verified before merge to dev
- The workflow file parses as YAML and lists only `windows-latest`, with Python 3.9 and 3.12.
- No scrubber code or tests changed.

## Check before merge to main
- [ ] **RC-13-01** · verify: manual · areas: ci
  **What:** only the two Windows checks run.
  **How:** open the dev -> main pull request and look at its checks.
  **Expected:** `windows-latest / Python 3.9` and `windows-latest / Python 3.12` are listed for dev's latest commit and both pass; there are no macOS or Linux checks.

## Known gaps and accepted risks
- **macOS and Linux are not tested by CI:** a problem on only those systems shows up only when someone runs the tests there. Accepted by the owner, since the scrubber will be used only on Windows.
