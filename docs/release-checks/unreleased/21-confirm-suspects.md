---
pr: 21
title: Approve, change or deny suspected numbers on the page
commits: [44c479d, 9a47a19, 28b05e7, be711db, 73c7c0b, eb80b88, cb5afbd, fcda167, 99a6f9b, 27cc4b3, 8c35c6c]
areas: [scrubber/confirm.py, scrubber/ui.py, scrubber/ui_static, scrubber/run.py, scrubber/scrub.py, scrubber/suspects.py, scrubber/detectors.py, scrubber/dictionary.py, scrubber/settings.py, README.md]
resolves: [RC-19-06]
---

## Verified before merge to dev
- Automated, on 8c35c6c: 1,658 tests pass on macOS with Python 3.12, 99% coverage. The 14 browser tests pass in Chrome.
- **Approved SSN in every format:** one made-up number in several layouts, in a CSV and its file name, a workbook, a Word file (split over runs, and in a workbook inside it) and a PDF. All were readable before and gone after, in both modes. A phone and an amount beside them stayed.
- **The tests can fail:** the code was broken on purpose in 21 ways, 12 in the server and 9 in the page and whole program. A test failed each time.
- **The page:** looked at in Chrome, wide and as narrow as a phone.
- **Together with PRs 20 and 22 (the merge of dev):** the full suite passes on macOS with 99% coverage, and the 24 browser tests pass in Chrome. They click every button, and approve in CSV, Excel, Word and PDF files and in a run of several files. Scrub again keeps the checkbox's choice of full or masked numbers, and a file's "still readable" count leaves out denied numbers.

## Check before merge to main
- [ ] **RC-21-01** · verify: manual · areas: dictionary
  **What:** approving keeps the dictionary usable in real Excel.
  **How:** use a copy of the real dictionary, with a column of your own. On the page, scrub a file with a new account, click Approve and Scrub again. Open the dictionary in Excel.
  **Expected:** no repair message. The account is a new row at the bottom with the ID the page named. Your own columns, the formatting and leading zeros are as before. A dated backup is beside it.
- [ ] **RC-21-02** · verify: manual · areas: dictionary, windows
  **What:** a dictionary that is open in Excel is left alone.
  **How:** on Windows, open the dictionary in Excel, then approve an account and click Scrub again. Close Excel and click again.
  **Expected:** the first click says beside the button that it is open in Excel, and the decisions stay. The second works.
- [ ] **RC-21-03** · verify: manual · areas: page
  **What:** the buttons work in Safari, also without a mouse.
  **How:** in Safari, scrub a file with several suspected numbers. Approve, Undo, Deny, Undo, Deny, Scrub again and download. Do it again with only the keyboard.
  **Expected:** every step works. After each decision the row stays in place with Undo beside it, and the focus is on Undo.
- [ ] **RC-21-04** · verify: manual · areas: ssn, page
  **What:** an SSN and an account approved one after the other are both hidden.
  **How:** in a file with a 9-digit SSN without a label and a new account, approve the SSN and scrub again. Then approve the account and scrub again.
  **Expected:** both are gone from the last copy. The SSN isn't in the dictionary.
- [ ] **RC-21-05** · verify: manual · areas: page
  **What:** Deny is remembered only for these results.
  **How:** deny one number, approve another and click Scrub again. Then choose the same file and click Scrub.
  **Expected:** after the first the number is under Denied. After the second it is listed again.
- [ ] **RC-21-06** · verify: manual · areas: file names
  **What:** the earlier copy with the number in its name is pointed out.
  **How:** scrub a file named with a new account number, approve it and scrub again.
  **Expected:** the page names the earlier copy. The new copy's name holds the ID.
- [ ] **RC-21-07** · verify: manual · areas: page
  **What:** the list is quick to read on real statements.
  **How:** scrub copies of a few real statements and decide about every number.
  **Expected:** each number is easy to recognise from the number and its place, also with **Show original numbers in the results** unticked, and it is clear what each button will do.
- [ ] **RC-21-08** · verify: manual · areas: page, accessibility
  **What:** the buttons work with a screen reader.
  **How:** go through the list with VoiceOver or Narrator.
  **Expected:** each button says which number it is for, and each decision is announced.

## Known limits
- Approved SSNs aren't saved, so a new Scrub lists them again.
- An earlier copy with an approved number in its name is named, not deleted.
- An account with a word joined to it (`87654321-paid`) stays listed after the number is added.
- At most 1,000 undecided numbers in a group are shown. More appear after approving some and scrubbing again.
- Approving a number can take away the reason the one beside it was listed. That one can then drop off the list although it is still readable, also when it was undecided.
- A file that failed isn't listed, so its numbers can't be approved.
- An Excel cell with a decimal part (`234567890.5`) isn't replaced when those 9 digits are approved as an SSN. The workbook is refused instead: no new copy is made, and the page says so.
