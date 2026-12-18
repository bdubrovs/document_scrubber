"""
The Excel account dictionary: Account Number -> Account ID.

WHERE IT SITS
    cli.py loads the dictionary once before any file is scrubbed and saves it
    once after every file is done. scrub.py asks it for the ID of each
    account number it finds.

DATA FLOW
    accounts.xlsx (first sheet, header row 1: "Account Number", "Account ID")
      -> load(): every row checked, numbers normalised, lookup table built
      -> id_for(): known number -> its ID; new number -> next ID (ACC004),
         remembered in memory only
      -> save(): backup copy, then new rows appended and the file replaced
         in one step

KEY RULES
    * Matching ignores leading zeros, dashes and spaces: Excel often turns
      000012345 into 12345, and documents write 0000-12345. All are the same
      account. (So "12345" and "0012345" can never be two different accounts.)
    * Existing rows are never changed or reordered; new rows are appended.
    * New numbers are written as text so their leading zeros survive.
    * Problems in the file (missing columns, one number with two IDs, one ID
      for two numbers, half-filled rows) stop the run before anything is
      scrubbed. Error messages show only the last 3 digits of a number.
    * The file is written once, at the end, through a temporary file and an
      atomic rename, so a crash can never leave it half-written.
    * Excel's lock file (~$accounts.xlsx) means the workbook is open; we stop
      instead of fighting Excel for the file.
"""

from __future__ import annotations

import os
import re
import shutil
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import openpyxl

from scrubber.detectors import digits_only

NUMBER_HEADER = "account number"
ID_HEADER = "account id"

# An ID is a prefix followed by digits: "ACC001" -> ("ACC", "001").
_ID_PATTERN = re.compile(r"^(.*?)(\d+)$")


class DictionaryError(Exception):
    """The dictionary file is missing, unreadable, or has bad rows."""


class DictionaryLockedError(DictionaryError):
    """The dictionary is open in Excel, so it can't safely be written."""


def normalize_account(raw) -> str:
    """Return the matching key for an account number.

    Keeps digits only and drops leading zeros ("0000-12345" -> "12345").
    All zeros becomes "0". Accepts text or a number from an Excel cell.
    """
    return digits_only(_cell_text(raw)).lstrip("0") or "0"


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
    """Lookup table from account number to ID, plus new IDs made this run.

    Create one with AccountDictionary.load(path, ...). Not thread-safe; the
    scrubber is single-threaded.
    """

    def __init__(self, path: Path, number_col: int, id_col: int, last_row: int,
                 ids_by_key: Dict[str, str], id_prefix: str, id_width: int, next_number: int,
                 stamp: Optional[Tuple[int, int]] = None):
        self.path = path
        self._number_col = number_col      # 1-based column of "Account Number"
        self._id_col = id_col              # 1-based column of "Account ID"
        self._last_row = last_row          # last row holding data; append after it
        self._ids_by_key = ids_by_key      # normalised number -> ID
        self._id_prefix = id_prefix
        self._id_width = id_width
        self._next_number = next_number
        self._new_rows: List[Tuple[str, str]] = []  # (number text, ID) added this run
        self._new_keys = set()                      # normalised numbers added this run
        # Size and modified time, to notice edits made during the run.
        # load() passes the stamp it took BEFORE reading, so an edit saved
        # while the file was being read is noticed too.
        self._stamp = stamp if stamp is not None else _file_stamp(path)

    # ----------------------------------------------------------------- load
    @classmethod
    def load(cls, path: Path, new_id_prefix: str = "ACC", new_id_digits: int = 3) -> "AccountDictionary":
        """Read and check the dictionary file.

        new_id_prefix / new_id_digits are used only when the file has no IDs
        yet; otherwise new IDs continue the file's own pattern.
        Raises DictionaryError (or DictionaryLockedError) on any problem.
        """
        path = Path(path)
        if not path.is_file():
            raise DictionaryError(f"dictionary not found: {path}")
        if lock_file_for(path).exists():
            raise DictionaryLockedError(
                f"dictionary is open in Excel ({path.name}); close it and run again")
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
        last_id: Optional[str] = None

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
            if _ID_PATTERN.match(id_text):
                last_id = id_text

        # New IDs follow the pattern of the last patterned ID in the file.
        if last_id is not None:
            prefix, digits = _ID_PATTERN.match(last_id).groups()
            width = len(digits)
            # Continue after the highest number already used with this prefix.
            used = []
            for existing in key_of_id:
                match = _ID_PATTERN.match(existing)
                if match and match.group(1) == prefix:
                    used.append(int(match.group(2)))
            next_number = max(used) + 1
        else:
            prefix, width, next_number = new_id_prefix, new_id_digits, 1

        return cls(path, number_col, id_col, last_row, ids_by_key, prefix, width, next_number,
                   stamp)

    # --------------------------------------------------------------- lookup
    def is_known(self, digits: str) -> bool:
        """True if this number is in the file or was added this run."""
        return bool(digits) and normalize_account(digits) in self._ids_by_key

    def id_for(self, raw: str) -> Tuple[str, bool]:
        """Return (ID, is_new) for an account number as found in a document.

        A new number gets the next ID; the same new number seen again (in
        any file this run) gets the same ID. is_new is True for every
        occurrence of a number first added during this run, so the report can
        flag it wherever it appears.
        """
        key = normalize_account(raw)
        if key in self._ids_by_key:
            return self._ids_by_key[key], key in self._new_keys
        existing_ids = set(self._ids_by_key.values())
        new_id = self._make_id()
        while new_id in existing_ids:  # never reuse an ID, even an odd one
            new_id = self._make_id()
        self._ids_by_key[key] = new_id
        self._new_keys.add(key)
        # Store the digits as found, so leading zeros are kept in the file.
        self._new_rows.append((digits_only(raw), new_id))
        return new_id, True

    def _make_id(self) -> str:
        new_id = f"{self._id_prefix}{self._next_number:0{self._id_width}d}"
        self._next_number += 1
        return new_id

    @property
    def new_rows(self) -> List[Tuple[str, str]]:
        """(number, ID) pairs added this run, in the order they were made."""
        return list(self._new_rows)

    # ----------------------------------------------------------------- save
    def save(self, backup: bool = True) -> Optional[Path]:
        """Append this run's new rows to the file. Returns the backup path.

        Does nothing (returns None) when no new rows were made. Raises
        DictionaryLockedError if Excel opened the file during the run.
        """
        if not self._new_rows:
            return None
        if lock_file_for(self.path).exists():
            raise DictionaryLockedError(
                f"dictionary is open in Excel ({self.path.name}); close it and run again")
        if _file_stamp(self.path) != self._stamp:
            raise DictionaryError(
                f"{self.path.name} was changed while the run was going; nothing was "
                f"added to it. Run again")

        backup_path = self._backup() if backup else None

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
                        f"{self.path.name}: row {row} is not empty; nothing was added")
            cell = sheet.cell(row=row, column=self._number_col, value=number)
            cell.number_format = "@"  # text format keeps leading zeros
            sheet.cell(row=row, column=self._id_col, value=new_id)

        # Write a temp file next to the real one, then swap it in at once.
        temp = self.path.with_name(f".{self.path.stem}.saving-{os.getpid()}{self.path.suffix}")
        try:
            workbook.save(temp)
            os.replace(temp, self.path)
        finally:
            if temp.exists():
                temp.unlink()
        self._last_row = row
        self._new_rows.clear()
        self._stamp = _file_stamp(self.path)
        return backup_path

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


def _file_stamp(path: Path) -> Tuple[int, int]:
    """(size, modified time in ns) of a file, to tell whether it changed."""
    info = Path(path).stat()
    return info.st_size, info.st_mtime_ns


def _last_used_row(sheet, *columns: int) -> int:
    """The last row with a value in any of the given columns (1 if none)."""
    last = 1
    for row in range(sheet.max_row, 1, -1):
        if any(sheet.cell(row=row, column=c).value not in (None, "") for c in columns):
            last = row
            break
    return last
