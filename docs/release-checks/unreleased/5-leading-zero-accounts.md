---
pr: 5
title: Account numbers compared ignoring leading zeros everywhere
commits: [4205807, 7e9ede5, d198a00, 437b620, dbab43e]
areas: [scrubber/run.py, scrubber/detectors.py, scrubber/dictionary.py, scrubber/safety.py, scrubber/scrub.py, README.md]
resolves: []
---

## Verified before merge to dev
- Automated: 778 tests, all passing, 97.98% line+branch coverage, with network access blocked.
  - **Shared key:** `account_key()` gives `000123456`, `123456`, `000-123456` and full-width digits the same key; the dictionary, the review list and the safety check all use it.
  - **Safety check:** after `000123456` (or `123456`, or `0000-123456`) is replaced, any other zero/dash form of 6+ digits left in the saved file fails it. ZIP-length forms, longer different numbers and SSN records are not affected. 20,000 values over a 50,000-number text checks in under 10 s.
  - **End to end:** one account written `12345`, `0000012345`, `0087654321` and bare `87654321` across a CSV and a workbook gets one ID per account and one new dictionary row. In last3 mode a .docx with `Account 0087654321` and bare `87654321` fails instead of shipping.
- Also fixed: `Heartbeat.stop()` now waits for its thread. CI on macOS / Python 3.9 caught a refresh touching `.alive` after `stop()` (`test_heartbeat_refreshes`); the test then passed 30 runs in a row locally.
- Before the fix, `leftover_reason` returned None for `ref 123456` after `000123456` was replaced (reproduced by hand).

## Check before merge to main
**Changed by PR 19:** RC-5-02: this now depends on the dictionary. With the account in it, expect both forms to be masked and the file to be scrubbed; without it, expect both to stay readable and the account to be listed, with no FAILED file.

- [ ] **RC-5-01** · verify: manual · areas: dictionary, excel
  **What:** a real dictionary whose numbers Excel stored without zeros still matches padded statements.
  **How:** with a dictionary row stored as a number (`12345678`), scrub a real statement that writes it `0012345678` and one that writes `12345678`.
  **Expected:** both show the same Account ID; no new dictionary row is added.
- [x] **RC-5-02** · verify: done 2026-12-23 on macOS with made-up data (see 14-release-dev-to-main.md) · areas: last3, safety
  **What:** last3 mode refuses a file that keeps the account in another zero form.
  **How:** in last3 mode, scrub a .docx with `Account 0087654321` in one paragraph and `87654321` alone in another.
  **Expected:** the file is reported FAILED with "a replaced account value is still readable"; nothing is written for it.
