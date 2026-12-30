"""
The Excel account dictionary: Account Number -> Account ID.

WHERE IT SITS
    run.py loads the dictionary once before any file is scrubbed. scrub.py asks
    it which numbers are accounts and for their IDs. A run only ever reads it.
    confirm.py calls id_for() and save() after a person approves accounts on
    the Scrub tab. manage.py calls id_for(), save() and remove() when a person
    adds or removes accounts on the Dictionary tab.

DATA FLOW
    accounts.xlsx (first sheet, header row 1: "Account Number", "Account ID")
      -> load(): every row checked, numbers normalised, lookup table built
      -> is_known() / known_id(): is this number listed, and its ID
    Adding accounts (confirm.py and manage.py, only after a person approved):
      -> id_for(): known number -> its ID; new number -> the ID the person
         typed or the next ACCT ID (ACCT4), remembered in memory only
      -> save(): safety checks, reload verification, backup copy, then new
         rows appended and the file replaced in one step
    Removing an account (manage.py, via Dictionary tab):
      -> remove(): safety checks, clears the row's cells in a temp copy,
         verifies the reload matches, then atomically replaces the file

KEY RULES
    * No run adds rows: a number that only looks like an account is listed for
      a person to judge (suspects.py). confirm.py and manage.py are the only
      modules that call id_for() or save(), and only after a person explicitly
      approved accounts on the page.  A plain run leaves the file, its folder
      and its lock file completely alone.
    * Rows are changed only by remove(): it empties the row's cells but never
      deletes the row (delete_rows() doesn't adjust formulas or tables).  The
      blank row stays; load() already skips blank rows.
    * Matching ignores leading zeros, dashes and spaces: Excel often turns
      000012345 into 12345, and documents write 0000-12345. All are the same
      account. (So "12345" and "0012345" can never be two different accounts.)
    * Numbers with letters (AB-0012345) are matched by their letters and
      digits, ignoring case, dashes and spaces but NOT leading zeros, and
      never equal a digits-only number ("AB12345" is not "12345").
    * A number cell with a note in it ("12345678 (closed)") stops the run.
      Read as a number with letters it would match nothing, and the account
      would silently stay in every document.
    * The IDs this program makes are always ACCT plus a plain number with no
      leading zeros (ACCT1, ACCT2 ... ACCT10), whatever the file's other IDs
      look like. A person can type another ID; manage.py checks it.
      Numbering continues after the highest ACCT number ever used: the
      file (any case, any zero padding: acct12 and ACCT0012 both count as
      12) and the LAST_ID_PROPERTY custom document property (written by
      remove() so the highest number survives a removal). An ACCT ID is never
      given to two accounts, even after the account with that ID is removed.
      IDs in other formats (ACC001, CUST-7) are kept as they are and don't
      affect the numbering; once removed, they aren't remembered.
    * Adding never changes or reorders existing rows; new rows are appended.
    * New numbers are written as text so their leading zeros survive.
    * Problems in the file (missing columns, one number with two IDs, one ID
      for two numbers, half-filled rows) stop the run before anything is
      scrubbed. Error messages show only the last 3 digits of a number.
    * The file is written through a temporary file and an atomic rename, so
      a crash can never leave it half-written.
    * Two programs saving at once never both succeed: the save holds an
      operating-system lock on a small file next to the dictionary
      (.accounts.xlsx.scrubber-lock), and refuses if the dictionary changed
      since it was read. Without the lock, two saves ending together both
      passed that check and the later one silently dropped the earlier one's
      new rows, so the same IDs stood for different accounts. The
      lock is released by the operating system even if the program
      crashes, so it can never be left stuck. The lock file itself stays:
      deleting it could let two runs lock different files.
    * Excel's lock file (~$accounts.xlsx) means the workbook is open; we stop
      instead of fighting Excel for the file.
    * save() and remove() refuse before writing if the file is read-only, isn't
      named .xlsx (Excel wouldn't open what openpyxl writes), or holds
      macros, charts, pictures, pivot tables, embedded files or newer Excel
      features that openpyxl would silently drop on resave.  The temp file is created
      with mode 0600 and then copymode copies the owner's permissions before
      the atomic replace, so the saved file keeps whatever mode the owner set.
    * save() and remove() reload the saved temp file and compare every account
      mapping and the next-ID counter: if anything is different (a formula in
      the Account Number or Account ID column is the most common cause), they
      refuse before touching the original.  The backup is made only after that
      check passes.
"""

from __future__ import annotations

import errno
import os
import re
import shutil
import sys
import zipfile
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Sequence, Set, Tuple

import openpyxl
from openpyxl.packaging.custom import StringProperty

from scrubber.detectors import account_chars, account_key, digits_only, has_letters, normalize_separators

NUMBER_HEADER = "account number"
ID_HEADER = "account id"

# Every ID this program adds is ID_PREFIX plus a plain number: ACCT1.
ID_PREFIX = "ACCT"

# An ACCT ID in any case and zero padding: "ACCT0012" -> "0012".
_ACCT_ID = re.compile(rf"^{ID_PREFIX}(\d+)$", re.IGNORECASE)

# Custom document property that records the highest ACCT number ever used,
# so a removed account's ID is never given to another account.
LAST_ID_PROPERTY = "Scrubber last ACCT number"

# Zip members that openpyxl drops silently when it resaves a workbook.
# Any member whose name starts with one of these prefixes triggers a refusal.
# Cell comments use xl/drawings/commentsDrawing..., so they are NOT matched.
_LOST_ON_SAVE = (
    "xl/vbaProject.bin",
    "xl/media/",
    "xl/charts/",
    "xl/drawings/drawing",
    "xl/pivotTables/",
    "xl/embeddings/",
    "xl/threadedComments/",             # comments with replies
    "xl/slicers/", "xl/timelines/",     # filter buttons
    "xl/activeX/", "xl/ctrlProps/",     # buttons and other form controls
    "xl/richData/",                     # pictures placed in a cell, linked data
    "xl/metadata.xml",                  # marks formulas that spill, like =SORT()
    "xl/connections.xml", "xl/queryTables/",  # data from outside the workbook
)
# Not listed: xl/persons/ (Excel writes it without any comment too) and
# customXml/ (labels other programs attach). Losing them changes nothing that
# the owner sees in the workbook.

# Newer Excel features kept in an extension list inside a sheet: dropdown lists
# that take their values from another sheet, sparklines, some conditional
# formatting. openpyxl drops the whole list. Typed text can't match: its "<" is
# escaped in the file.
_SHEET_EXTENSIONS = re.compile(rb"<(?:\w+:)?extLst\b")


def has_note(number_text: str) -> bool:
    """True if a number cell with letters holds more than an account number.

    "12345678 (closed)", "12345678 old", "Checking 12345678" and
    "12345678/AB" do; "AB 1234567" and "12-AB-34567" don't. A note is: any
    character besides letters, digits, dashes and spaces; a word of more
    than 3 letters; or a separate word after the number. Cells with no
    letters are never checked: only their digits count, as always.
    """
    text = normalize_separators(number_text).strip()
    if not has_letters(text):
        return False
    if not re.fullmatch(r"[^\W_]+(?:[- ]+[^\W_]+)*", text):
        return True
    if any(word.isalpha() and len(word) > 3 for word in re.split(r"[- ]+", text)):
        return True
    words = text.split()
    return len(words) > 1 and words[-1].isalpha()


def looks_like_new_id(text: str) -> bool:
    """True if text has the shape of an ID this program makes (ACCT12).

    Any case and zero padding, so a hand-typed acct0012 counts too.
    """
    return _ACCT_ID.match(text.strip()) is not None


class DictionaryError(Exception):
    """The dictionary file is missing, unreadable, or has bad rows."""


class DictionaryLockedError(DictionaryError):
    """The dictionary is open in Excel, so it can't safely be written."""


@dataclass(frozen=True)
class Entry:
    """One row from the dictionary: its Excel row number, the number as written, its ID.

    number and account_id are excluded from repr so they never appear in
    logs, tracebacks or test output.
    """

    row: int
    number: str = field(repr=False)
    account_id: str = field(repr=False)


def normalize_account(raw) -> str:
    """Return the matching key for an account number.

    See detectors.account_key: "0000-12345" -> "12345", "ab-0123" ->
    "AB0123". Accepts text or a number from an Excel cell.
    """
    return account_key(_cell_text(raw))


def _cell_text(value) -> str:
    """Turn an Excel cell value into text without float noise.

    12345 -> "12345", 12345.0 -> "12345", "000012345" -> "000012345".
    """
    if isinstance(value, bool):  # bool is an int subclass; never a number here
        return str(value)
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def _tail(key: str) -> str:
    """Last 3 digits of a number for error messages (never the full number)."""
    return key[-3:]


def lock_file_for(path: Path) -> Path:
    """The lock file Excel creates next to a workbook it has open."""
    return path.with_name("~$" + path.name)


class AccountDictionary:
    """Lookup table from account number to ID, plus IDs made since loading it.

    Create one with AccountDictionary.load(path). Not thread-safe; the
    scrubber is single-threaded.
    """

    def __init__(self, path: Path, number_col: int, id_col: int, last_row: int,
                 ids_by_key: Dict[str, str], next_number: int,
                 stamp: Optional[Tuple[int, int]] = None,
                 rows: Sequence[Entry] = ()):
        self.path = path
        self._number_col = number_col      # 1-based column of "Account Number"
        self._id_col = id_col              # 1-based column of "Account ID"
        self._last_row = last_row          # last row holding data; append after it
        self._ids_by_key = ids_by_key      # normalised number -> ID
        # The same IDs as a set. is_id() is asked about every code with
        # letters in every file; searching the table's values each time made
        # a run slower the bigger the dictionary was.
        self._ids = set(ids_by_key.values())
        # IDs with enough digits to be taken for an account number, whole or in
        # part, such as CUST_170012 (see in_id), and the length of the longest.
        self._long_ids: Set[str] = set()
        self._longest_id = 0
        for account_id in self._ids:
            self._note_long_id(account_id)
        self._next_number = next_number
        self._new_rows: List[Tuple[str, str]] = []  # (number text, ID) not saved yet
        self._new_keys = set()                      # normalised numbers added since loading
        # Size and modified time, to notice edits made before save().
        # load() passes the stamp it took BEFORE reading, so an edit saved
        # while the file was being read is noticed too.
        self._stamp = stamp if stamp is not None else _file_stamp(path)
        # Every accepted row in file order, including duplicate written forms.
        # entries() filters these to one per normalised number.
        self._rows: List[Entry] = list(rows)

    # ----------------------------------------------------------------- load
    @classmethod
    def load(cls, path: Path) -> "AccountDictionary":
        """Read and check the dictionary file.

        New IDs will be ACCT<n>, after the highest ACCT number in the file.
        Raises DictionaryError (or DictionaryLockedError) on any problem.
        """
        path = Path(path)
        if not path.is_file():
            raise DictionaryError(
                f"dictionary not found: {path} (only accounts listed in it are replaced, whether "
                f"by IDs or by their last 3 digits; copy accounts.template.xlsx to start one)")
        if lock_file_for(path).exists():
            raise DictionaryLockedError(
                f"dictionary is open in Excel ({path.name}); close it and try again")
        stamp = _file_stamp(path)
        try:
            # Normal (not read-only) mode reads every cell. Read-only mode
            # trusts the sheet's stored size, which some tools write too
            # small, hiding the last rows.
            workbook = openpyxl.load_workbook(path, data_only=True)
        except Exception as exc:  # openpyxl raises many types for bad files
            raise DictionaryError(f"cannot open dictionary {path.name} ({type(exc).__name__})") from None

        try:
            rows = list(workbook.worksheets[0].iter_rows(values_only=True))
            # Read the highest-ever ACCT number from the workbook's custom
            # properties before closing it.  remove() writes it so a removed
            # account's ID is never reused.
            last_used = _last_id_used(workbook)
        finally:
            workbook.close()

        # Find the two columns in the header row, ignoring case and spaces.
        header = [str(v).strip().lower() if v is not None else "" for v in (rows[0] if rows else ())]
        if NUMBER_HEADER not in header or ID_HEADER not in header:
            raise DictionaryError(
                f"{path.name}: the first sheet needs columns 'Account Number' and "
                f"'Account ID' in row 1")
        number_col = header.index(NUMBER_HEADER) + 1
        id_col = header.index(ID_HEADER) + 1

        ids_by_key: Dict[str, str] = {}
        row_of_key: Dict[str, int] = {}
        key_of_id: Dict[str, Tuple[str, int]] = {}
        last_row = 1
        # Start from the property value so a removed account's ID is not
        # reused even when that ID no longer appears in any row.
        highest_acct = last_used
        entry_rows: List[Entry] = []

        for row_number, row in enumerate(rows[1:], start=2):
            number = row[number_col - 1] if len(row) >= number_col else None
            account_id = row[id_col - 1] if len(row) >= id_col else None
            number_text = "" if number is None else _cell_text(number)
            id_text = "" if account_id is None else _cell_text(account_id)
            if not number_text and not id_text:
                continue  # blank row
            last_row = row_number
            if not number_text or not id_text:
                raise DictionaryError(f"{path.name}: row {row_number} has only one of number and ID")
            if not digits_only(number_text):
                raise DictionaryError(f"{path.name}: row {row_number} Account Number has no digits")
            if has_note(number_text):
                raise DictionaryError(
                    f"{path.name}: row {row_number} Account Number holds a word or symbol besides "
                    f"the number; move notes to another column, and write letters that belong to "
                    f"the number without spaces (AB1234567)")

            key = normalize_account(number_text)
            # Same number listed twice: fine if the ID matches, an error if not.
            if key in ids_by_key and ids_by_key[key] != id_text:
                raise DictionaryError(
                    f"{path.name}: rows {row_of_key[key]} and {row_number} give the account "
                    f"ending {_tail(key)} two different IDs")
            # Same ID used for two different numbers.
            if id_text in key_of_id and key_of_id[id_text][0] != key:
                raise DictionaryError(
                    f"{path.name}: rows {key_of_id[id_text][1]} and {row_number} both use "
                    f"ID {id_text} for different accounts")
            ids_by_key[key] = id_text
            row_of_key.setdefault(key, row_number)
            key_of_id.setdefault(id_text, (key, row_number))
            match = _ACCT_ID.match(id_text)
            if match:
                highest_acct = max(highest_acct, int(match.group(1)))
            # Record every accepted row (including duplicates) so entries()
            # can list them and remove() can clear all written forms.
            entry_rows.append(Entry(row_number, number_text, id_text))

        # New IDs continue after the highest ACCT number, wherever it sits.
        return cls(path, number_col, id_col, last_row, ids_by_key, highest_acct + 1, stamp,
                   rows=entry_rows)

    # --------------------------------------------------------------- lookup
    def is_known(self, number: str) -> bool:
        """True if this number is in the file or was added with id_for()."""
        return bool(digits_only(number)) and normalize_account(number) in self._ids_by_key

    def known_id(self, raw: str) -> str:
        """The ID of a number for which is_known() is True. Never adds one.

        Raises KeyError for any other number, without quoting it.
        """
        if not self.is_known(raw):
            raise KeyError("number not in the dictionary")
        return self._ids_by_key[normalize_account(raw)]

    def is_id(self, text: str) -> bool:
        """True if text is one of the file's IDs, or shaped like a new one.

        Used so an ID ("ACCT4", or an older style typed into the file such as
        "ACC004") is never taken for an account number with letters: a
        second run over scrubbed output must change nothing.
        """
        text = text.strip()
        return text in self._ids or looks_like_new_id(text)

    def _note_long_id(self, account_id: str) -> None:
        """Remember an ID that in_id must know, if it has enough digits."""
        if len(digits_only(account_id)) >= 4:
            self._long_ids.add(account_id)
            self._longest_id = max(self._longest_id, len(account_id))

    def in_id(self, text: str, start: int, end: int) -> bool:
        """True if text[start:end] is one of the file's IDs in text, or part of one.

        A number is looked for by itself, so in the ID "CUST_170012" the end
        would be read as an account number when a copy is scrubbed again. The
        ID must stand whole: with no letter or digit touching it. Unlike is_id,
        the shape alone is not enough: "Acct44332211" may be a real account.
        """
        if not self._long_ids:
            return False
        first, last = max(end - self._longest_id, 0), start + self._longest_id
        ends = [b for b in range(end, min(last, len(text)) + 1)
                if not (text[b - 1:b].isalnum() and text[b:b + 1].isalnum())]
        return any(text[a:b] in self._long_ids
                   for a in range(first, start + 1)
                   if not (a and text[a - 1].isalnum() and text[a:a + 1].isalnum()) for b in ends)

    def id_for(self, raw: str, own_id: Optional[str] = None) -> Tuple[str, bool]:
        """Return (ID, is_new) for an account number a person approved.

        A new number gets own_id, already checked by manage.check_id, or the
        next ACCT ID without one; asked again, the same number keeps its ID.
        is_new is True for a number added since the file was loaded. Never
        call this for a number that was only found in a document.
        """
        key = normalize_account(raw)
        if key in self._ids_by_key:
            return self._ids_by_key[key], key in self._new_keys
        # Never a reused ID: numbering starts past every ACCT ID in the
        # file (any case or padding), and other IDs can't look like ACCT<n>.
        new_id = own_id or self._make_id()
        self._ids_by_key[key] = new_id
        self._ids.add(new_id)
        self._note_long_id(new_id)
        self._new_keys.add(key)
        # Store the letters and digits as found, so leading zeros are kept.
        self._new_rows.append((account_chars(raw), new_id))
        return new_id, True

    def _make_id(self) -> str:
        new_id = f"{ID_PREFIX}{self._next_number}"
        self._next_number += 1
        return new_id

    def next_ids(self, count: int) -> List[str]:
        """The IDs the next count new accounts would get. Reserves nothing."""
        return [f"{ID_PREFIX}{self._next_number + n}" for n in range(count)]

    @property
    def new_rows(self) -> List[Tuple[str, str]]:
        """(number, ID) pairs not saved yet, in the order they were made."""
        return list(self._new_rows)

    def entries(self) -> List[Entry]:
        """Every accepted row in file order, one entry per normalised number.

        When the same account appears on more than one row (different written
        forms like 000012345 and 12345), only the first row is returned.
        """
        seen: Set[str] = set()
        result: List[Entry] = []
        for entry in self._rows:
            key = normalize_account(entry.number)
            if key not in seen:
                seen.add(key)
                result.append(entry)
        return result

    @property
    def stamp(self) -> Tuple[int, int]:
        """(size, mtime_ns) of the file when it was last loaded or saved."""
        return self._stamp

    def same_id(self, account_id: str) -> Optional[str]:
        """The ID in the file that reads the same as account_id, or None.

        Case, dashes and other signs are ignored: a person would take
        SMITH-1 and smith1 for the same account.
        """
        wanted = account_chars(account_id).upper()
        return next((known for known in self._ids if account_chars(known).upper() == wanted), None)

    def holds_a_number(self, account_id: str) -> bool:
        """True if account_id contains the number of an account in the file.

        Such an ID would write that number into the scrubbed copies. Numbers
        with fewer than 4 letters and digits are too short to tell.
        """
        chars, digits = account_chars(account_id).upper(), digits_only(account_id)
        return any(key in (chars if has_letters(key) else digits)
                   for key in self._ids_by_key if len(key) >= 4)

    def is_same_as_an_id(self, number: str) -> bool:
        """True if number looks like an ID rather than an account number.

        Catches both IDs this program creates (ACCT12, acct-009) and other
        ID styles in the file (CUST-7) so they are never stored as numbers.
        """
        # ACCT-shaped text, any case or zero padding.
        if looks_like_new_id(account_chars(number)):
            return True
        # Any ID in the dictionary whose digits match (e.g. CUST-7 == CUST7).
        return any(
            bool(digits_only(account_id)) and
            normalize_account(account_id) == normalize_account(number)
            for account_id in self._ids
        )

    # ----------------------------------------------------------------- save
    def save(self, backup: bool = True) -> Optional[Path]:
        """Append the new rows to the file. Returns the backup path.

        Does nothing (returns None) when no new rows were made. Raises
        DictionaryLockedError if Excel opened the file since it was loaded.
        Raises DictionaryError if the file is read-only, holds content that
        openpyxl would drop on resave, or cannot round-trip its mappings.
        """
        if not self._new_rows:
            return None
        self._check_can_save()
        with save_lock(self.path):
            return self._save_locked(backup)

    def _save_locked(self, backup: bool) -> Optional[Path]:
        """save(), once this process holds the save lock."""
        self._check_unchanged()
        workbook = openpyxl.load_workbook(self.path)
        sheet = workbook.worksheets[0]
        # Append after the last row that really holds something in either
        # column, and never write over a cell that has a value.
        row = max(self._last_row, _last_used_row(sheet, self._number_col, self._id_col))
        for number, new_id in self._new_rows:
            row += 1
            for column in (self._number_col, self._id_col):
                if sheet.cell(row=row, column=column).value not in (None, ""):
                    raise DictionaryError(
                        f"{self.path.name}: row {row} is not empty; nothing was saved")
            cell = sheet.cell(row=row, column=self._number_col, value=number)
            cell.number_format = "@"  # text format keeps leading zeros
            sheet.cell(row=row, column=self._id_col, value=new_id)
        backup_path = self._swap_in(workbook, backup)
        self._last_row = row
        self._new_rows.clear()
        return backup_path

    def _check_can_save(self) -> None:
        """Raise before taking the save lock if the file can't be written.

        Checks the Excel lock file and the zip content.  Both save() and
        remove() call this before they acquire save_lock.
        """
        if lock_file_for(self.path).exists():
            raise DictionaryLockedError(
                f"dictionary is open in Excel ({self.path.name}); close it and try again")
        _refuse_unsafe_save(self.path)

    def _check_unchanged(self) -> None:
        """Raise if the file changed since it was loaded.

        Called inside save_lock so only one save at a time runs this check.
        """
        if _file_stamp(self.path) != self._stamp:
            raise DictionaryError(
                f"{self.path.name} was changed while the run was going or the page was open "
                f"(maybe by another run), so nothing was saved. Try again")

    def _swap_in(self, workbook, backup: bool) -> Optional[Path]:
        """Save the workbook to a temp file, verify it, then replace the real file.

        Steps: save to temp, reload and verify every mapping and next-ID
        counter, copy permissions, optionally make a backup, do the atomic
        replace, and update self._stamp.  The backup is made only after all
        checks pass so a refused save leaves nothing behind.
        """
        with _temp_beside(self.path) as temp:
            workbook.save(temp)
            # Reload with data_only so formula cells read as None, which
            # surfaces the problem before the original is touched.
            try:
                reloaded = AccountDictionary.load(temp)
            except DictionaryError:
                reloaded = None
            if (reloaded is None or
                    reloaded._ids_by_key != self._ids_by_key or
                    reloaded._next_number != self._next_number):
                raise DictionaryError(
                    f"{self.path.name} can't be saved safely from here (a formula in its "
                    f"Account Number or Account ID column is one cause); change the accounts "
                    f"in Excel. Nothing was saved")
            # Copy permissions from the original so the replacement keeps the
            # owner's chosen mode (e.g. 0600 for a private file).
            shutil.copymode(self.path, temp)
            # Make the backup only after all checks pass.
            backup_path = self._backup() if backup else None
            os.replace(temp, self.path)
        # Update the stamp to the file we just wrote.
        self._stamp = _file_stamp(self.path)
        return backup_path

    def remove(self, row: int, backup: bool = True) -> Tuple[Entry, Optional[Path]]:
        """Empty every cell of an account's row(s) and return the removed entry.

        Call this on a freshly loaded dictionary.  Load again before any
        other use because _ids_by_key and _rows are modified here.

        The row's cells in every column that belongs to the same contiguous
        heading block (number, ID, notes, etc.) are set to None.  The row
        stays in the sheet so row numbers of other rows don't change;
        load() already skips blank rows.  Formulas in the owner's other
        columns are left in place; they hold no typed text.

        Raises KeyError if no account lives in that row.
        Raises DictionaryError for merged cells, macros, formula IDs,
        changed file, or read-only.
        Raises DictionaryLockedError if Excel has the file open.
        """
        # Find the entry that lives in that row.
        try:
            entry = next(e for e in self.entries() if e.row == row)
        except StopIteration:
            raise KeyError("no account in that row")
        # Collect every _rows entry for the same normalised number so all
        # written forms (e.g. 000012345 and 12345) are cleared together.
        key = normalize_account(entry.number)
        rows_to_clear = [e for e in self._rows if normalize_account(e.number) == key]

        self._check_can_save()
        with save_lock(self.path):
            self._check_unchanged()
            workbook = openpyxl.load_workbook(self.path)
            sheet = workbook.worksheets[0]
            cols = _table_columns(sheet, self._number_col, self._id_col)

            # Phase 1: check every target cell for merged ranges before
            # clearing any, so a refusal leaves the file completely untouched.
            for e in rows_to_clear:
                for c in cols:
                    cell = sheet.cell(row=e.row, column=c)
                    if any(cell.coordinate in mr for mr in sheet.merged_cells.ranges):
                        raise DictionaryError(
                            f"{self.path.name}: row {e.row} has merged cells; "
                            f"remove this account in Excel. Nothing was saved")

            # Phase 2: clear cells.  Formulas outside the number and ID
            # columns are left so the owner's prefilled formulas survive.
            for e in rows_to_clear:
                for c in cols:
                    cell = sheet.cell(row=e.row, column=c)
                    if cell.data_type == "f" and c not in (self._number_col, self._id_col):
                        continue
                    cell.value = None
                    cell.comment = None
                    cell.hyperlink = None

            # Record the highest ACCT number ever used so a reloaded
            # dictionary won't reuse this account's ID.  Only written when at
            # least one ACCT ID has been assigned.
            if self._next_number > 1:
                if LAST_ID_PROPERTY in workbook.custom_doc_props.names:
                    workbook.custom_doc_props.props.remove(
                        workbook.custom_doc_props[LAST_ID_PROPERTY])
                workbook.custom_doc_props.append(
                    StringProperty(name=LAST_ID_PROPERTY,
                                   value=str(self._next_number - 1)))

            # Update in-memory state before _swap_in so the verification
            # (reloaded._ids_by_key == self._ids_by_key) can pass.
            del self._ids_by_key[key]
            self._rows = [e for e in self._rows if normalize_account(e.number) != key]

            return entry, self._swap_in(workbook, backup)

    def _backup(self) -> Path:
        """Copy the file to <name>.backup-YYYYmmdd-HHMMSS[-N].xlsx and return it."""
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        target = self.path.with_name(f"{self.path.stem}.backup-{stamp}{self.path.suffix}")
        counter = 1
        while target.exists():
            counter += 1
            target = self.path.with_name(f"{self.path.stem}.backup-{stamp}-{counter}{self.path.suffix}")
        shutil.copy2(self.path, target)
        return target


def save_lock_path(path: Path) -> Path:
    """The lock file next to the dictionary (.accounts.xlsx.scrubber-lock)."""
    return path.with_name(f".{path.name}.scrubber-lock")


@contextmanager
def save_lock(path: Path) -> Iterator[None]:
    """Hold the dictionary's save lock, or raise DictionaryError at once.

    The lock belongs to the open lock file, so the operating system frees
    it when the file is closed, including when the program crashes. It
    never waits: whoever finds the lock taken would find the dictionary
    changed anyway once the other save ends, so it stops straight away.
    """
    lock_path = save_lock_path(path)
    try:
        handle = open(lock_path, "a+b")
    except PermissionError:
        # On a shared folder the lock file may belong to someone else.
        # Locking works on a file opened read-only, so try that.
        try:
            handle = open(lock_path, "rb")
        except FileNotFoundError:
            # There is no lock file: the folder itself refused to make one.
            raise DictionaryError(f"the folder holding {path.name} is read-only, or you don't "
                                  f"have permission to save in it; nothing was saved") from None
        except OSError as exc:
            raise DictionaryError(f"can't open the lock file next to {path.name}: "
                                  f"{exc.strerror or exc}") from None
    except OSError as exc:
        raise DictionaryError(f"can't create the lock file next to {path.name}: "
                              f"{exc.strerror or exc}") from None
    try:
        try:
            _lock(handle)
        except OSError as exc:
            if exc.errno in LOCK_TAKEN:
                raise DictionaryError(
                    f"another run is saving {path.name} right now; nothing was saved "
                    f"here. Try again when it has finished") from None
            raise DictionaryError(
                f"the folder holding {path.name} doesn't support file locks "
                f"({exc.strerror or exc}); nothing was saved") from None
        try:
            yield
        finally:
            _unlock(handle)
    finally:
        handle.close()


# The errors that mean "someone else holds the lock" (others, such as a
# network drive without lock support, get their own message).
LOCK_TAKEN = {errno.EAGAIN, errno.EWOULDBLOCK, errno.EACCES, getattr(errno, "EDEADLOCK", errno.EAGAIN)}

if sys.platform == "win32":  # pragma: no cover (covered by the Windows CI run)
    import msvcrt

    def _lock(handle) -> None:
        """Lock the file's first byte without waiting (Windows)."""
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)

    def _unlock(handle) -> None:
        """Release the lock taken by _lock (Windows)."""
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
else:
    import fcntl

    def _lock(handle) -> None:
        """Take an exclusive lock without waiting (macOS, Linux)."""
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _unlock(handle) -> None:
        """Release the lock taken by _lock (macOS, Linux)."""
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _file_stamp(path: Path) -> Tuple[int, int]:
    """(size, modified time in ns) of a file, to tell whether it changed."""
    info = Path(path).stat()
    return info.st_size, info.st_mtime_ns


def _refuse_unsafe_save(path: Path) -> None:
    """Raise DictionaryError before writing if the file can't be saved safely.

    Three situations are caught here, before any temp file is created:
    - The file is not writable by the current process (read-only file or
      a folder the user can't write to).
    - The file isn't named .xlsx: Excel would refuse to open the result.
    - The file holds zip members that openpyxl drops silently on resave:
      macros (xl/vbaProject.bin), charts (xl/charts/), pictures
      (xl/media/), drawing objects (xl/drawings/drawing...), pivot tables
      (xl/pivotTables/), embedded files (xl/embeddings/) and the others in
      _LOST_ON_SAVE; or a sheet has an extension list, which is dropped too.  Cell
      comments live in xl/drawings/commentsDrawing..., which does NOT
      match, so they are preserved.
    """
    if not os.access(path, os.W_OK):
        raise DictionaryError(f"{path.name} is read-only; nothing was saved")
    # openpyxl always writes a plain .xlsx workbook. Excel refuses to open one
    # that is named .xlsm (macros) or .xltx/.xltm (templates).
    if path.suffix.lower() != ".xlsx":
        raise DictionaryError(
            f"{path.name} is not an .xlsx file, so it can only be changed in Excel. "
            f"Nothing was saved")
    with zipfile.ZipFile(path) as zf:
        for name in zf.namelist():
            if name.startswith(_LOST_ON_SAVE) or (
                    name.startswith("xl/worksheets/") and name.endswith(".xml")
                    and _SHEET_EXTENSIONS.search(zf.read(name))):
                raise DictionaryError(
                    f"{path.name} holds macros, pictures, charts or other Excel features "
                    f"(such as a dropdown list from another sheet) that would be lost; "
                    f"change the accounts in Excel. Nothing was saved")


def _last_used_row(sheet, *columns: int) -> int:
    """The last row with a value in any of the given columns (1 if none)."""
    last = 1
    for row in range(sheet.max_row, 1, -1):
        if any(sheet.cell(row=row, column=c).value not in (None, "") for c in columns):
            last = row
            break
    return last


@contextmanager
def _temp_beside(path: Path) -> Iterator[Path]:
    """Yield a private temp file next to path, then delete it in finally.

    The file is created with mode 0600 (owner read/write only) so it is
    never readable by other users, even briefly.  Any leftover temp from a
    previous crashed run is removed first.  The caller writes to the path,
    then os.replace() it into place; after that the file no longer exists
    so the finally unlink is a no-op.
    """
    temp = path.with_name(f".{path.stem}.saving-{os.getpid()}{path.suffix}")
    temp.unlink(missing_ok=True)
    os.close(os.open(temp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    try:
        yield temp
    finally:
        # Only reached when an exception prevented the atomic replace,
        # or in tests that don't complete the swap.
        if temp.exists():
            temp.unlink()


def _table_columns(sheet, *columns: int) -> List[int]:
    """Return the sorted union of all columns reachable from each given column.

    Starting at each column, walk left and right along row 1 while the
    heading cell is not None or blank.  A side table separated from the
    main columns by an empty heading is therefore never included.
    """
    def has_heading(column: int) -> bool:
        """True if row 1 of the column holds more than spaces."""
        value = sheet.cell(row=1, column=column).value
        return value is not None and bool(str(value).strip())

    result: Set[int] = set()
    for col in columns:
        # Walk left (and include the starting column itself).
        c = col
        while c >= 1 and has_heading(c):
            result.add(c)
            c -= 1
        # Walk right from the column after the starting column.
        c = col + 1
        while has_heading(c):
            result.add(c)
            c += 1
    return sorted(result)


def _last_id_used(workbook) -> int:
    """The highest ACCT number ever used, stored in a custom document property.

    Returns 0 if the property is absent or holds a non-integer value.
    Written by remove() so a removed account's ID is never reused.
    """
    if LAST_ID_PROPERTY not in workbook.custom_doc_props.names:
        return 0
    text = str(workbook.custom_doc_props[LAST_ID_PROPERTY].value)
    return int(text) if re.fullmatch(r"[0-9]{1,18}", text) else 0


def restore(path: Path, content: bytes, expected: Tuple[int, int]) -> Tuple[int, int]:
    """Put earlier bytes back into the dictionary file and return the new stamp.

    Used by manage.undo_removal to reverse a remove() call.  The file is
    written through a temp and an atomic replace, the same as save().

    Raises DictionaryLockedError if Excel has the file open.
    Raises DictionaryError if the file is read-only, or if it changed since
    the content was captured (the stamp no longer matches).
    """
    # Check the Excel lock file before anything else.
    if lock_file_for(path).exists():
        raise DictionaryLockedError(
            f"dictionary is open in Excel ({path.name}); close it and try again")
    if not os.access(path, os.W_OK):
        raise DictionaryError(f"{path.name} is read-only; nothing was saved")
    with save_lock(path):
        # Confirm the file hasn't changed since the content was captured.
        if _file_stamp(path) != expected:
            raise DictionaryError(
                f"{path.name} was changed since then, so this can't be undone. "
                f"Nothing was saved")
        with _temp_beside(path) as temp:
            temp.write_bytes(content)
            shutil.copymode(path, temp)
            os.replace(temp, path)
        # Read the stamp while still holding the lock, so it can only describe
        # the bytes put back here, never another program's later save.
        return _file_stamp(path)
