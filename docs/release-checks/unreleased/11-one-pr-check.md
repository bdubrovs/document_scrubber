---
pr: 11
title: One test check on pull requests, all systems after merge
commits: [ee06d15]
areas: [.github/workflows/tests.yml, .github/workflows/tests-all-systems.yml, README.md, CLAUDE.md]
resolves: []
---

## Verified before merge to dev
- Both workflow files parse as YAML; the six-job matrix is unchanged apart from its name, comments and trigger.
- No scrubber code or tests changed.

## Check before merge to main
- [ ] **RC-11-01** · verify: manual · areas: ci
  **What:** Windows, macOS and Linux are still tested after a merge into dev.
  **How:** open the dev -> main pull request and look at its checks.
  **Expected:** the six "tests on all systems" results are listed for dev's latest commit and all pass, along with the single `tests` check.
