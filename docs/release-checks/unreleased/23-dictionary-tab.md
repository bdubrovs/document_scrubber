---
pr: 23
title: See, add and remove dictionary accounts on the page
commits: [1f4f3cf, 88debe0, ce558f7, 6a147cb, 5eb7da5, a0005c9, 9a5f3ea, 7915a08, 9920f0b, 59f5066, 8cc19cd, 6e976ff, 742d872, 4234de3, 95f8e4a, 23cbe2a]
areas: [scrubber/manage.py, scrubber/dictionary.py, scrubber/ui.py, scrubber/ui_static, scrubber/confirm.py, scrubber/settings.py, settings.example.ini, README.md]
resolves: []
---

## Verified before merge to dev
- Automated, on 23cbe2a: 1,829 tests pass on macOS with Python 3.12, 99% coverage. The 36 browser tests pass in Chrome.
- **The whole job:** in the real program with the network blocked, an account was added and replaced in the next scrub, removed and left readable, then brought back by Undo with the same ID. No answer or terminal line held the full number.
- **The tests can fail:** six safety checks were taken out on purpose, one at a time: the check for a changed file, the SSN check, the highest ID, masking, the edge of the table and the double-click guard. A test failed each time.
- **Unusual workbooks:** an Excel table that starts at column B with its columns swapped, numbers stored as numbers, a filter, conditional formatting and the owner's own workbook properties. All were kept, as read back with openpyxl.
- **The page:** looked at in Chrome, in light and dark, wide and as narrow as a phone.

## Check before merge to main
- [ ] **RC-23-01** · verify: manual · areas: dictionary
  **What:** the dictionary stays usable in real Excel after changes on the tab.
  **How:** use a copy of the real dictionary, with a column of your own. If the tab says the file holds features that would be lost, note which it has. On the Dictionary tab add an account, remove another one, undo that, and remove it again. Open the file in Excel.
  **Expected:** no repair message. The new account is at the bottom with its leading zeros. The removed row is empty, with your own column's text in it gone too. Everything else, formatting included, is as before. One dated backup is beside the file.
- [ ] **RC-23-02** · verify: manual · areas: dictionary, windows
  **What:** a dictionary that is open in Excel is left alone.
  **How:** on Windows, open the Dictionary tab, then open the dictionary in Excel. Click Remove on a row. Close Excel and click **Try again**, then Remove. Open it in Excel again and click Undo; close Excel and click Undo again.
  **Expected:** while Excel is open the tab says so and nothing changes. After closing it, both work.
- [ ] **RC-23-03** · verify: manual · areas: dictionary
  **What:** a removed ID isn't given out again after Excel saved the file.
  **How:** remove the account with the highest ACCT number. Open the file in Excel, change any cell, save and close. Add a new account on the tab.
  **Expected:** the new account gets the next number, not the removed one.
- [ ] **RC-23-04** · verify: manual · areas: page
  **What:** the tab works in Safari, also without a mouse.
  **How:** in Safari find, add, remove and undo an account. Do it again with only the keyboard.
  **Expected:** every step works. After Add the cursor is still in the field, and after Remove the focus is on Undo.
- [ ] **RC-23-05** · verify: manual · areas: page, accessibility
  **What:** the tab works with a screen reader.
  **How:** go through it with VoiceOver or Narrator: find, add, a number that is refused, remove, undo.
  **Expected:** each Remove button says its number and ID. Results and errors are announced.
- [ ] **RC-23-06** · verify: manual · areas: page
  **What:** it is clear on the real dictionary what the tab will do.
  **How:** find a few real accounts, masked and in full, and read the texts.
  **Expected:** each account is easy to find, and it is clear that a removed number stays readable in later copies.
- [ ] **RC-23-07** · verify: manual · areas: settings, page
  **What:** a new dictionary is checked before the Settings tab saves its path.
  **How:** remove an account on the Dictionary tab. On the Settings tab enter the path of a workbook with a wrong header and click Save. Then enter a good dictionary and save. Open the Dictionary tab.
  **Expected:** the first is refused beside the field and nothing is saved. The second is saved and says how many accounts it lists. The Dictionary tab shows the new file, with no message or Undo from the old one.
- [ ] **RC-23-08** · verify: manual · areas: page
  **What:** an account can be added with an ID of your own.
  **How:** on the Dictionary tab add a made-up number with the ID `SMITH-1`, and scrub a file that holds the number. Add another number with the ID `smith1`, then without an ID.
  **Expected:** the copy shows `SMITH-1`. `smith1` is refused because it is taken, and both fields keep what you typed. Without an ID the account gets the next `ACCT` number.
- [ ] **RC-23-09** · verify: manual · areas: page
  **What:** an ID of your own can be typed for an account approved on the Scrub tab.
  **How:** scrub a file with two made-up accounts that aren't in the dictionary. Approve both, type `ACCT1` as the ID of the first and click Scrub again. Change it to `LEE-1`, leave the other ID empty and click again.
  **Expected:** the first click is refused, names the number by its last 3 digits, adds nothing and keeps your decisions. The second adds both; the copy shows `LEE-1` and the next `ACCT` ID.

## Known limits
- IDs you type yourself aren't remembered after a removal, so the page can't stop you from using one again.
- An account can't be edited. To change its ID, remove it and add it again with the new one.
- Undo goes back one step only.
- The highest ID used is stored in the workbook's properties. If another program saves the file without them, the ID of a removed last account can be given out again.
- A removed row stays in the sheet as an empty row.
- Only an `.xlsx` dictionary can be changed from the page. This now also goes for Scrub again, and so does the longer list of Excel features below.
- A dictionary with macros, pictures, charts, comments with replies, slicers, form controls, data connections, sparklines, formulas that fill several cells (such as =SORT), dropdown lists from another sheet, some conditional formatting (such as data bars), merged cells in the row, or formulas in the number or ID column has to be changed in Excel.
