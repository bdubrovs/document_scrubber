---
pr: 18
title: Match PDF table values to the heading above them
commits: [db721c8, aacf1a3, c4557a3, 6ba0f33, 2dc0a33, 45559b5, 0f197b7, 56fe4e5, 73c751b, 01b4fb9, 6e70695, 05c5426, 0bcebc3, 055b04b, f558bdb]
areas: [scrubber/handlers/pdf_columns.py, scrubber/handlers/pdf_handler.py, scrubber/detectors.py, scrubber/scrub.py, README.md]
resolves: []
---

## Verified before merge to dev
- Automated, on f558bdb: 1201 tests pass, 99% coverage (the 3 browser tests were skipped).
- **PDF tables:** 800 random sets of made-up table pages were scrubbed in both account modes, on 05c5426. No account or SSN was missed, no look-alike was replaced that `dev` (before PR 17) leaves alone, and a second scrub changed nothing. Shorter runs of 200 on 0bcebc3 and 150 on f558bdb also missed none and changed nothing the second time.
- **Tight layouts:** 6,048 small pages with text such as `ACCT4` of their own were compared with `dev`, on 05c5426: 624 more accounts found, 171 fewer (see RC-18-05, RC-18-06 and the PR's open findings).
- **Speed:** one page of 8,000 cells took 0.6 to 1.4 s, on 05c5426.

## Check before merge to main
**Changed by PR 19:** RC-18-01, RC-18-04, RC-18-05, RC-18-06 and RC-18-07: only accounts in the dictionary are replaced; expect new ones, and order numbers that used to be replaced, to stay readable and be listed or left alone, and no new dictionary row.

- [ ] **RC-18-01** · verify: manual · areas: pdf, dictionary
  **What:** a real bank PDF adds only accounts to the dictionary.
  **How:** scrub one, then look at the new rows in the dictionary and compare the scrubbed copy with the original.
  **Expected:** every new row is an account number, and every account under an "Account Number" heading is replaced. Known exceptions are under "Accepted gaps" below.
- [ ] **RC-18-02** · verify: manual · areas: pdf, speed
  **What:** a long statement is still scrubbed in reasonable time.
  **How:** time a long real statement with the released version and with this one.
  **Expected:** no noticeable difference, or somewhat longer where many more accounts are now replaced.
- [ ] **RC-18-03** · verify: manual · areas: excel, word
  **What:** a number after a known account, with only a space between, is no longer taken as an account.
  **How:** in an Excel or Word file, write a number from the dictionary, a space and another made-up number, with no word like "account" near them. Scrub it.
  **Expected:** the first number is replaced; the second is listed for review.
- [ ] **RC-18-04** · verify: manual · areas: pdf, review list
  **What:** in a PDF, if account numbers run down a column under "Accounts:" with other numbers beside them, only the first may be replaced; the rest are listed for review.
  **How:** scrub a PDF laid out like that and read its review list.
  **Expected:** every account not replaced is in the review list.
- [ ] **RC-18-05** · verify: manual · areas: pdf, review list
  **What:** in a PDF, if an order or reference number stands before the account number in the same row under "Account Number", the first number may be replaced and the account only listed for review.
  **How:** scrub a PDF laid out like that and read its review list.
  **Expected:** an account not replaced is in the review list.
- [ ] **RC-18-06** · verify: manual · areas: pdf
  **What:** a PDF that already contains text such as `ACCT4` or `XXX-XX-XXXX` of its own can have numbers near it missed or wrongly replaced.
  **How:** scrub such a PDF and check the numbers near that text by hand.
  **Expected:** accounts directly under their label are replaced; any other account near that text is replaced or in the review list.
- [ ] **RC-18-07** · verify: manual · areas: pdf, second scrub
  **What:** if "Account" is followed by an SSN and another number is on the next line, scrubbing the scrubbed copy again can replace that number too (already so before this PR).
  **How:** scrub a PDF with a made-up example of this, then scrub the scrubbed copy.
  **Expected:** the first scrub replaces the SSN; only that next-line number may change in the second.

## Accepted gaps
- The first number after a heading row that ends in "Account Number" is replaced even if it is an order number, as before.
- Headings don't carry over to the next page: new accounts there are listed for review.
- Values printed far to the side of their heading are listed for review.
- "Accounts:" followed by numbers in separate cells of one row: new ones from the second on are listed for review.
