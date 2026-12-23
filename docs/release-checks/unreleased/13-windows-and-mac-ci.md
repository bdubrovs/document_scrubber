---
pr: 13
title: Run the tests on Windows and macOS with Python 3.12
commits: [f72dd2a, 246fb7d, cdb9476, 5df7861]
areas: [.github/workflows/tests.yml, .github/workflows/retry-tests.yml, requirements-dev.txt, README.md, CLAUDE.md]
resolves: []
---

## Verified before merge to dev
- The workflow file parses as YAML and lists only `windows-latest` and `macos-latest`, with Python 3.12.
- With `tomli` and `exceptiongroup` removed, pip finds every pinned test library, checksums included, for Python 3.12 on Windows and macOS.
- The retry's decision rule, run without restarting anything on six past failed attempts, chose to retry the five where a Mac never started and left the one real test failure alone.
- No scrubber code or tests changed.

## Check before merge to main
- [ ] **RC-13-01** · verify: manual · areas: ci
  **What:** only the Windows and macOS checks run.
  **How:** open the dev -> main pull request and look at its checks.
  **Expected:** `windows-latest` and `macos-latest`, each with Python 3.12, are listed for dev's latest commit and both pass; there are no Linux or Python 3.9 checks.

## Check after merge to main
- [ ] **RC-13-02** · verify: manual · areas: ci
  **What:** a job that never got a machine is run again by itself.
  **How:** GitHub runs the retry only from main, so after the merge, wait for a "tests" run that fails with "The job was not acquired by Runner", then open the Actions tab.
  **Expected:** a "retry tests" run follows it, and the "tests" run shows a second attempt with only the unsuccessful jobs run again. It stops after three attempts. A run with a real test failure is not retried.

## Known gaps and accepted risks
- **Only Python 3.12 is supported and tested:** the scrubber doesn't check the version, so it still starts on others, untested. An environment built with another version needs rebuilding with 3.12 (README, "Setup").
- **Linux is not tested by CI:** a problem on only Linux shows up only when someone runs the tests there. Accepted by the owner.
- **macOS checks can still fail without running:** GitHub sometimes has no Mac free and gives up after about 15 minutes. The retry covers up to three attempts, and only once it is on main. Otherwise, use "Re-run failed jobs" on the run's page.
- **The restart itself is untested until it is on main:** see RC-13-02.
