"""
WHAT IS UNDER TEST
    scrubber/dictionary.py: loading, checking, looking up, extending and
    saving the Excel account dictionary.

HOW IT WORKS
    Each test writes a small dictionary .xlsx into tmp_path with the
    write_dictionary helper from conftest.py and reads it back with
    read_dictionary. Excel's lock file is simulated by creating ~$name.
    Another run's save is simulated by holding save_lock() in the test.
"""

from __future__ import annotations

import os
import re
import stat
import sys
import zipfile

import pytest

from scrubber.dictionary import (
    AccountDictionary,
    DictionaryError,
    DictionaryLockedError,
    Entry,
    lock_file_for,
    normalize_account,
    restore,
    save_lock,
    save_lock_path,
)
from tests.conftest import SAMPLE_ROWS, read_dictionary, write_dictionary


# Scenario: the user's own example dictionary.
# Protects: existing IDs are reused for every written form of the number.
# A failure means known accounts get new or wrong IDs.
@pytest.mark.parametrize("raw", ["000012345", "12345", "0000-12345", "00 0012 345"])
def test_existing_ids_reused(dictionary_path, raw):
    d = AccountDictionary.load(dictionary_path)
    assert d.is_known(raw.replace(" ", "").replace("-", ""))
    assert d.id_for(raw) == ("ACCT1", False)
    assert d.new_rows == []


# Scenario: numbers stored as Excel numbers (leading zeros already lost).
# Protects: 12345 in the file still matches 000012345 in a document.
# A failure means dictionaries typed into Excel don't match anything.
def test_numeric_cells_match(tmp_path):
    path = write_dictionary(tmp_path / "d.xlsx", [(12345, "ACCT1"), (23456.0, "ACCT2")])
    d = AccountDictionary.load(path)
    assert d.id_for("000012345") == ("ACCT1", False)
    assert d.id_for("23456") == ("ACCT2", False)


# Scenario: two new numbers, one of them seen twice.
# Protects: new IDs continue the sequence; one number gets one ID.
# A failure means duplicate or colliding IDs.
def test_new_ids_continue_sequence(dictionary_path):
    d = AccountDictionary.load(dictionary_path)
    assert d.id_for("000099999") == ("ACCT4", True)
    assert d.id_for("0000-99999") == ("ACCT4", True)  # still flagged as new this run
    assert d.id_for("555666777") == ("ACCT5", True)
    assert d.is_known("99999")
    assert d.new_rows == [("000099999", "ACCT4"), ("555666777", "ACCT5")]


# Scenario: save after adding rows.
# Protects: new rows are appended as text (zeros kept), old rows untouched,
# a backup is made, and nothing else changes.
# A failure means the user's dictionary is damaged or loses leading zeros.
def test_save_appends_and_backs_up(dictionary_path):
    d = AccountDictionary.load(dictionary_path)
    d.id_for("000099999")
    backup = d.save(backup=True)
    assert backup is not None and backup.exists()
    assert read_dictionary(backup) == SAMPLE_ROWS
    assert read_dictionary(dictionary_path) == SAMPLE_ROWS + [("000099999", "ACCT4")]
    # Reloading sees the new row as known.
    assert AccountDictionary.load(dictionary_path).id_for("99999") == ("ACCT4", False)


# Scenario: save twice in the same second, and with backups off.
# Protects: backups never overwrite each other; backup=False makes none.
# A failure means an earlier backup is lost.
def test_backup_names_are_unique(dictionary_path):
    d = AccountDictionary.load(dictionary_path)
    d.id_for("111111111")
    first = d.save()
    d.id_for("222222222")
    second = d.save()
    assert first != second and first.exists() and second.exists()
    d.id_for("333333333")
    assert d.save(backup=False) is None
    assert len(list(dictionary_path.parent.glob("accounts.backup-*"))) == 2


# Scenario: nothing new found during a run.
# Protects: the dictionary file isn't touched and no backup is made.
# A failure means needless writes and backups on every run.
def test_save_without_changes_does_nothing(dictionary_path):
    before = dictionary_path.stat().st_mtime_ns
    assert AccountDictionary.load(dictionary_path).save() is None
    assert dictionary_path.stat().st_mtime_ns == before
    assert not list(dictionary_path.parent.glob("*.backup-*"))


# Scenario: blank rows in the middle and formatted-but-empty rows at the end.
# Protects: new rows go right after the last real row; blanks are ignored.
# A failure means new rows are lost far below the data or overwrite data.
def test_blank_rows_ignored(tmp_path):
    path = write_dictionary(tmp_path / "d.xlsx", [("1111111", "ACCT1"), (None, None), ("2222222", "ACCT2")])
    d = AccountDictionary.load(path)
    d.id_for("3333333")
    d.save(backup=False)
    assert read_dictionary(path)[-1] == ("3333333", "ACCT3")


# Scenario: an empty dictionary (headers only).
# Protects: the first new ID is ACCT1.
# A failure means a crash on an empty dictionary, or IDs in another format.
def test_empty_dictionary_starts_at_acct0001(tmp_path):
    path = write_dictionary(tmp_path / "d.xlsx", [])
    d = AccountDictionary.load(path)
    assert d.id_for("12345678") == ("ACCT1", True)
    assert d.id_for("87654321") == ("ACCT2", True)


# Scenario: the user's dictionary uses other ID names (ACC001, CUST-17,
# SPECIAL), with no ACCT IDs at all.
# Protects: new IDs are still ACCT<n>, starting at ACCT1; the other
# names are kept and their numbers don't move the count.
# A failure means new rows copy the user's own naming (ACC002, CUST-18)
# instead of the required ACCT<n> format.
def test_other_id_names_never_copied(tmp_path):
    rows = [("1111111", "ACC001"), ("2222222", "CUST-17"), ("3333333", "SPECIAL")]
    path = write_dictionary(tmp_path / "d.xlsx", rows)
    d = AccountDictionary.load(path)
    assert d.id_for("1111111") == ("ACC001", False)
    assert d.id_for("4444444") == ("ACCT1", True)
    assert d.id_for("5555555") == ("ACCT2", True)
    d.save(backup=False)
    assert read_dictionary(path) == rows + [("4444444", "ACCT1"), ("5555555", "ACCT2")]


# Scenario: ACCT IDs mixed with other names, the last row not an ACCT ID.
# Protects: numbering continues after the highest ACCT number wherever it
# sits, not after the last row's ID.
# A failure means a new ID repeats an existing ACCT ID or copies CUST-90.
def test_numbering_follows_highest_acct_id(tmp_path):
    rows = [("1111111", "ACCT7"), ("2222222", "ACCT3"), ("3333333", "CUST-90")]
    path = write_dictionary(tmp_path / "d.xlsx", rows)
    assert AccountDictionary.load(path).id_for("4444444") == ("ACCT8", True)


# Scenario: ACCT IDs typed by hand in odd case or with zero padding
# (acct12, ACCT007, ACCT0005).
# Protects: they count toward the numbering by their number, so a new ID
# never repeats a number already used (no ACCT7 next to ACCT007), and new
# IDs themselves carry no padding.
# A failure means two IDs that read as the same account.
@pytest.mark.parametrize("existing, expected", [
    ("acct12", "ACCT13"),
    ("ACCT007", "ACCT8"),
    ("ACCT0005", "ACCT6"),
    ("Acct0099", "ACCT100"),
])
def test_hand_typed_acct_ids_counted(tmp_path, existing, expected):
    path = write_dictionary(tmp_path / "d.xlsx", [("1111111", existing)])
    assert AccountDictionary.load(path).id_for("2222222") == (expected, True)


# Scenario: new IDs crossing from one digit to two (ACCT9 -> ACCT10).
# Protects: IDs are the plain number, never zero-padded.
# A failure means ACCT09 / ACCT0010, or a reused ID.
def test_new_ids_are_plain_numbers(tmp_path):
    path = write_dictionary(tmp_path / "d.xlsx", [("1111111", "ACCT8")])
    d = AccountDictionary.load(path)
    assert [d.id_for(n)[0] for n in ("2222222", "3333333", "4444444")] == ["ACCT9", "ACCT10", "ACCT11"]


# Scenario: IDs out of order (ACCT3 above ACCT2).
# Protects: new IDs continue after the HIGHEST ACCT number.
# A failure means a new ID duplicates an existing one.
def test_new_id_after_highest_when_out_of_order(tmp_path):
    path = write_dictionary(tmp_path / "d.xlsx", [("1111111", "ACCT3"), ("2222222", "ACCT2")])
    d = AccountDictionary.load(path)
    assert d.id_for("3333333") == ("ACCT4", True)


# Scenario: a dictionary with mistakes.
# Protects: problems stop the run with the rows named and the number masked.
# A failure means a broken dictionary silently gives wrong IDs.
@pytest.mark.parametrize("rows, headers, message", [
    ([("1111111", "ACCT1"), ("01111111", "ACCT2")], None, "rows 2 and 3 give the account ending 111 two different IDs"),
    ([("1111111", "ACCT1"), ("2222222", "ACCT1")], None, "rows 2 and 3 both use ID ACCT1"),
    ([("1111111", None)], None, "row 2 has only one of number and ID"),
    ([(None, "ACCT1")], None, "row 2 has only one of number and ID"),
    ([("n/a", "ACCT1")], None, "row 2 Account Number has no digits"),
    ([("1111111", "ACCT1")], ("Number", "ID"), "needs columns 'Account Number' and 'Account ID'"),
])
def test_bad_dictionaries_rejected(tmp_path, rows, headers, message):
    path = write_dictionary(tmp_path / "d.xlsx", rows, headers or ("Account Number", "Account ID"))
    with pytest.raises(DictionaryError) as info:
        AccountDictionary.load(path)
    assert message in str(info.value)
    assert "1111111" not in str(info.value)


# Scenario: the same number listed twice with the same ID.
# Protects: harmless duplicates are accepted.
# A failure means users must clean harmless duplicates by hand.
def test_exact_duplicate_rows_allowed(tmp_path):
    path = write_dictionary(tmp_path / "d.xlsx", [("1111111", "ACCT1"), (1111111, "ACCT1")])
    assert AccountDictionary.load(path).id_for("1111111") == ("ACCT1", False)


# Scenario: header columns in a different order, with odd spacing/case.
# Protects: columns are found by name, not position.
# A failure means a reordered dictionary is read backwards.
def test_columns_found_by_name(tmp_path):
    path = write_dictionary(tmp_path / "d.xlsx", [("Notes", "ACCT9", "4444444")],
                            headers=("Comment", " ACCOUNT ID ", "account number"))
    d = AccountDictionary.load(path)
    assert d.id_for("4444444") == ("ACCT9", False)
    d.id_for("5555555")
    d.save(backup=False)
    assert read_dictionary(path)[-1] == (None, "ACCT10", "5555555")


# Scenario: the dictionary file doesn't exist.
# Protects: a clear error before anything is scrubbed or written.
# A failure means a confusing crash.
def test_missing_file(tmp_path):
    with pytest.raises(DictionaryError, match="dictionary not found"):
        AccountDictionary.load(tmp_path / "nope.xlsx")


# Scenario: the dictionary path points at a file that isn't a workbook.
# Protects: a clear error before anything is scrubbed.
# A failure means a confusing crash from inside openpyxl.
def test_not_an_excel_file(tmp_path):
    path = tmp_path / "d.xlsx"
    path.write_text("not excel")
    with pytest.raises(DictionaryError, match="cannot open dictionary"):
        AccountDictionary.load(path)


# Scenario: Excel's lock file exists when the run starts.
# Protects: the run stops instead of racing Excel for the file.
# A failure means rows added now could be lost when Excel saves.
def test_open_in_excel_on_load(dictionary_path):
    lock_file_for(dictionary_path).write_text("")
    with pytest.raises(DictionaryLockedError, match="open in Excel"):
        AccountDictionary.load(dictionary_path)


# Scenario: Excel opens the dictionary while the run is going.
# Protects: save refuses and leaves the file exactly as it was.
# A failure means the dictionary is written while Excel holds it.
def test_open_in_excel_on_save(dictionary_path):
    d = AccountDictionary.load(dictionary_path)
    d.id_for("99999999")
    lock_file_for(dictionary_path).write_text("")
    with pytest.raises(DictionaryLockedError):
        d.save()
    assert read_dictionary(dictionary_path) == SAMPLE_ROWS


# Scenario: the save itself fails half-way (disk error).
# Protects: the original file is untouched and no temp file is left behind.
# A failure means a crash could corrupt the user's dictionary.
def test_failed_save_leaves_file_untouched(dictionary_path, monkeypatch):
    import openpyxl.workbook.workbook as wbmod

    d = AccountDictionary.load(dictionary_path)
    d.id_for("99999999")

    def broken_save(self, filename):
        open(filename, "w").write("partial")
        raise OSError("disk full")

    monkeypatch.setattr(wbmod.Workbook, "save", broken_save)
    with pytest.raises(OSError):
        d.save(backup=False)
    monkeypatch.undo()
    assert read_dictionary(dictionary_path) == SAMPLE_ROWS
    assert not list(dictionary_path.parent.glob(".*saving*"))


# Scenario: normalisation directly.
# Protects: zeros, dashes, spaces and numeric cells all normalise alike.
# A failure means matching misses written variants.
@pytest.mark.parametrize("raw, key", [
    ("000012345", "12345"), ("0000-12345", "12345"), (12345, "12345"),
    (12345.0, "12345"), ("0000", "0"), ("１２３", "123"),
])
def test_normalize_account(raw, key):
    assert normalize_account(raw) == key


# Scenario: the sheet's stored size (<dimension ref>) claims fewer rows than
# it has, as some tools write it.
# Protects: every row is read, and new rows go after the real last row.
# A failure means existing mappings are silently overwritten or renumbered.
def test_wrong_stored_size_keeps_all_rows(tmp_path):
    import re, zipfile
    path = write_dictionary(tmp_path / "d.xlsx", SAMPLE_ROWS)
    fixed = tmp_path / "fixed.xlsx"
    with zipfile.ZipFile(path) as zin, zipfile.ZipFile(fixed, "w") as zout:
        for info in zin.infolist():
            data = zin.read(info)
            if info.filename.startswith("xl/worksheets/sheet"):
                data = re.sub(rb'<dimension ref="[^"]*"', b'<dimension ref="A1:B2"', data)
            zout.writestr(info, data)
    d = AccountDictionary.load(fixed)
    assert d.is_known("000034567")
    assert d.id_for("99999999") == ("ACCT4", True)
    d.save(backup=False)
    assert read_dictionary(fixed) == SAMPLE_ROWS + [("99999999", "ACCT4")]


# Scenario: someone edits and saves the dictionary while a run is going.
# Protects: the run refuses to save rather than overwrite their edit.
# A failure means a person's change to the dictionary is lost.
def test_refuses_save_after_outside_edit(tmp_path):
    import os
    path = write_dictionary(tmp_path / "d.xlsx", SAMPLE_ROWS)
    d = AccountDictionary.load(path)
    d.id_for("99999999")
    write_dictionary(path, SAMPLE_ROWS + [("000045678", "ACCT9")])
    os.utime(path, ns=(1, 1))
    with pytest.raises(DictionaryError, match="changed while the run"):
        d.save(backup=False)
    assert ("000045678", "ACCT9") in read_dictionary(path)


# Scenario: the next IDs are asked for, twice, then an account is added.
# Protects: they continue after the highest ACCT number and reserve nothing.
# A failure means the Excel list suggests an ID that is taken, or IDs are
# skipped for numbers nobody approved.
def test_next_ids_reserves_nothing(tmp_path):
    d = AccountDictionary.load(write_dictionary(tmp_path / "d.xlsx", SAMPLE_ROWS))
    assert d.next_ids(0) == [] and d.next_ids(2) == d.next_ids(2) == ["ACCT4", "ACCT5"]
    assert d.new_rows == [] and d.id_for("87654321") == ("ACCT4", True)


# Scenario: another run is saving the dictionary at the same moment.
# Protects: only one save at a time; the second refuses, keeps the file as
# the first left it, and can save normally once the lock is free (then the
# outside-edit check decides). Before the lock, two runs ending together
# both saved and the later one silently dropped the other's new rows.
# A failure means two runs can give one ID to two accounts.
def test_save_refused_while_another_run_saves(dictionary_path):
    d = AccountDictionary.load(dictionary_path)
    d.id_for("99999999")
    with save_lock(dictionary_path):
        with pytest.raises(DictionaryError, match="another run is saving"):
            d.save(backup=False)
    assert read_dictionary(dictionary_path) == SAMPLE_ROWS
    d.save(backup=False)  # lock free again: saves as normal
    assert read_dictionary(dictionary_path) == SAMPLE_ROWS + [("99999999", "ACCT4")]


# Scenario: two runs read the dictionary, then both save, one after the
# other (the lock lets each save run alone).
# Protects: the second save sees the first one's change and refuses, so
# no new row is lost and no ID is handed out twice.
# A failure means the later run overwrites the earlier run's rows.
def test_second_of_two_runs_refuses(dictionary_path):
    first, second = (AccountDictionary.load(dictionary_path) for _ in range(2))
    assert first.id_for("99999999") == ("ACCT4", True)
    assert second.id_for("88888888") == ("ACCT4", True)
    first.save(backup=False)
    with pytest.raises(DictionaryError, match="changed while the run"):
        second.save(backup=False)
    assert read_dictionary(dictionary_path) == SAMPLE_ROWS + [("99999999", "ACCT4")]


# Scenario: a save fails half-way, or the lock file can't be made.
# Protects: a failed save never leaves the lock held, and a folder where
# the lock file can't be created gives a clear error, not a crash.
# A failure means one failed save blocks every later run.
def test_save_lock_released_after_failure(dictionary_path, monkeypatch):
    import openpyxl.workbook.workbook as wbmod

    d = AccountDictionary.load(dictionary_path)
    d.id_for("99999999")
    monkeypatch.setattr(wbmod.Workbook, "save", lambda self, f: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(OSError):
        d.save(backup=False)
    monkeypatch.undo()
    with save_lock(dictionary_path):
        pass  # free again
    assert save_lock_path(dictionary_path).name == ".accounts.xlsx.scrubber-lock"

    monkeypatch.setattr("scrubber.dictionary.save_lock_path",
                        lambda path: path.parent / "missing-folder" / "lock")
    with pytest.raises(DictionaryError, match="can't create the lock file"):
        d.save(backup=False)


# Scenario: the dictionary sits on a drive without working file locks, or
# the lock file belongs to another user (a shared folder).
# Protects: no lock support gives its own clear message (not "another run
# is saving"); someone else's lock file is opened read-only and still locks.
# A failure means every run on such a folder fails with a misleading error.
def test_save_lock_unusual_folders(dictionary_path, monkeypatch):
    import errno

    import scrubber.dictionary as dictionary_module

    d = AccountDictionary.load(dictionary_path)
    d.id_for("99999999")

    def unsupported(handle):
        raise OSError(errno.ENOLCK, "No locks available")

    monkeypatch.setattr(dictionary_module, "_lock", unsupported)
    with pytest.raises(DictionaryError, match="doesn't support file locks"):
        d.save(backup=False)
    monkeypatch.undo()

    real_open = open
    opened = []

    def owned_by_someone_else(file, mode="r", *args, **kwargs):
        if str(file).endswith("scrubber-lock") and "a" in mode:
            raise PermissionError(13, "Permission denied")
        opened.append(mode)
        return real_open(file, mode, *args, **kwargs)

    save_lock_path(dictionary_path).write_bytes(b"")
    monkeypatch.setattr("builtins.open", owned_by_someone_else)
    with save_lock(dictionary_path):
        pass
    assert "rb" in opened
    monkeypatch.undo()
    with save_lock(dictionary_path):
        pass  # released
    def no_access(file, mode="r", *args, **kwargs):
        if str(file).endswith("scrubber-lock"):
            raise PermissionError(13, "Permission denied")
        return real_open(file, mode, *args, **kwargs)

    monkeypatch.setattr("builtins.open", no_access)
    with pytest.raises(DictionaryError, match="can't open the lock file"):
        d.save(backup=False)
    monkeypatch.undo()


# Scenario: the dictionary's folder is read-only, so no lock file can be made
# and there is none to open either.
# Protects: the message names the folder as the cause, and the dictionary stays
# as it was.
# A failure means the user reads "No such file" and looks for the wrong problem.
def test_read_only_folder_is_named(dictionary_path, monkeypatch):
    d = AccountDictionary.load(dictionary_path)
    d.id_for("99999999")
    before = dictionary_path.read_bytes()
    real_open = open

    def read_only(file, mode="r", *args, **kwargs):
        """open(), in a folder where no file can be made."""
        if str(file).endswith("scrubber-lock") and "a" in mode:
            raise PermissionError(13, "Permission denied")
        return real_open(file, mode, *args, **kwargs)

    monkeypatch.setattr("builtins.open", read_only)
    with pytest.raises(DictionaryError, match="folder holding accounts.xlsx is read-only"):
        d.save(backup=False)
    monkeypatch.undo()
    assert dictionary_path.read_bytes() == before


# Scenario: the shipped accounts.template.xlsx, used as is and filled in.
# Protects: the template loads as an empty dictionary, and once rows are
# typed into it (number column is text, so zeros stay) they are used and
# new rows are appended after them as ACCT IDs; its help sheet shows the
# ACCT1 style.
# A failure means users who start from the template get a broken dictionary
# or are told to type IDs in a style the scrubber no longer makes.
def test_template_loads_empty_and_filled(tmp_path):
    import shutil

    import openpyxl

    from scrubber.settings import PROJECT_ROOT

    template = PROJECT_ROOT / "accounts.template.xlsx"
    copy = tmp_path / "accounts.xlsx"
    shutil.copyfile(template, copy)
    assert AccountDictionary.load(copy).id_for("000012345") == ("ACCT1", True)

    workbook = openpyxl.load_workbook(copy)
    sheet = workbook.worksheets[0]
    assert sheet.cell(row=2, column=1).number_format == "@"
    assert sheet.cell(row=1000, column=1).number_format == "@"
    # The help sheet shows the ID style the scrubber really makes.
    help_text = " ".join(str(c.value) for row in workbook["How to fill in"].iter_rows()
                         for c in row if c.value)
    assert "ACCT1" in help_text and "ACC0" not in help_text
    sheet["A2"], sheet["B2"] = "000012345", "ACCT1"
    sheet["A3"], sheet["B3"] = "000023456", "ACCT2"
    workbook.save(copy)

    d = AccountDictionary.load(copy)
    assert d.id_for("12345") == ("ACCT1", False)
    assert d.id_for("000099999") == ("ACCT3", True)
    d.save(backup=False)
    filled = [row for row in read_dictionary(copy) if any(row)]
    assert filled == [("000012345", "ACCT1"), ("000023456", "ACCT2"), ("000099999", "ACCT3")]


# Scenario: an ID with 4 digits that is made after the file was loaded.
# Protects: its digits are known as part of an ID at once.
# A failure means a number in the tool's own new ID is listed as an account.
def test_new_id_is_known_as_an_id(tmp_path):
    path = write_dictionary(tmp_path / "many.xlsx", [("44332211", "ACCT1233")])
    dictionary = AccountDictionary.load(path)
    assert not dictionary.in_id("ref ACCT1234", 8, 12)
    assert dictionary.id_for("55443322") == ("ACCT1234", True)
    assert dictionary.in_id("ref ACCT1234", 8, 12)


# Scenario: the user's dictionary file has 0600 permissions.
# Protects: the saved replacement file keeps the owner's chosen permissions
# and doesn't widen access to other accounts on the same machine.
# A failure means private files become group- or world-readable after saving.
@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permissions only")
def test_save_keeps_permissions(tmp_path):
    path = write_dictionary(tmp_path / "d.xlsx", SAMPLE_ROWS)
    os.chmod(path, 0o600)
    d = AccountDictionary.load(path)
    d.id_for("99999999")
    d.save(backup=False)
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600


# Scenario: the dictionary file is read-only (0444 permissions).
# Protects: a clear error is raised before any write is attempted, and the
# file bytes are unchanged.
# A failure means an obscure OS error replaces the helpful message, or the
# file is damaged despite being read-only.
@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permissions only")
def test_save_refuses_read_only(tmp_path):
    if os.getuid() == 0:
        pytest.skip("root ignores read-only permissions")
    path = write_dictionary(tmp_path / "d.xlsx", SAMPLE_ROWS)
    os.chmod(path, 0o444)
    before = path.read_bytes()
    d = AccountDictionary.load(path)
    d.id_for("99999999")
    with pytest.raises(DictionaryError, match="read-only"):
        d.save(backup=False)
    assert path.read_bytes() == before


# Scenario: the Account ID column contains a formula with a cached value
# (e.g. the user typed =CONCAT(...) instead of a plain text ID).  openpyxl
# strips cached values when it resaves, so the reload gets None for that cell.
# Protects: the reload-and-compare check refuses before the original is
# replaced, and no backup is left behind.
# A failure means the user's formula ID silently disappears after the first
# approved account is saved.
def test_save_refuses_formula_ids(tmp_path):
    import re
    import zipfile as zf

    # Four data rows; the last one (B5) will be patched to hold a formula.
    rows = SAMPLE_ROWS + [("000045678", "ACCT8")]
    path = write_dictionary(tmp_path / "d.xlsx", rows)

    # Patch B5: replace its shared-string cell with a formula cell whose
    # cached value is the same string.  openpyxl strips <v> on resave, so
    # AccountDictionary.load(temp) gets None and the check refuses.
    patched = tmp_path / "formula.xlsx"
    with zf.ZipFile(path) as zin, zf.ZipFile(patched, "w") as zout:
        for info in zin.infolist():
            data = zin.read(info)
            if info.filename.startswith("xl/worksheets/sheet"):
                data = re.sub(
                    rb'<c r="B5"[^>]*>.*?</c>',
                    b'<c r="B5" t="str"><f>CONCAT("ACCT","8")</f><v>ACCT8</v></c>',
                    data,
                    flags=re.DOTALL,
                )
            zout.writestr(info, data)

    before = patched.read_bytes()
    d = AccountDictionary.load(patched)
    # The cached value is read correctly on first load.
    assert d.is_known("000045678")

    d.id_for("99999999")
    with pytest.raises(DictionaryError, match="can't be saved safely"):
        d.save(backup=True)  # asked for one, so "no backup" below means something
    assert patched.read_bytes() == before
    assert not list(tmp_path.glob("*.backup-*"))


# Scenario: the dictionary workbook holds a zip member that openpyxl would
# drop silently (a macro, a chart, or a picture).
# Protects: the save is refused with a clear message before any write, and
# the file bytes are unchanged.
# A failure means the user's macros, charts or pictures are silently deleted
# the first time an account is approved.
@pytest.mark.parametrize("member", [
    "xl/vbaProject.bin",
    "xl/charts/chart1.xml",
    "xl/media/image1.png",
])
def test_save_refuses_macros_and_charts(tmp_path, member):
    import zipfile as zf

    path = write_dictionary(tmp_path / "d.xlsx", SAMPLE_ROWS)

    # Add the extra member so the file looks like it has macros/charts/media.
    patched = tmp_path / "patched.xlsx"
    with zf.ZipFile(path) as zin, zf.ZipFile(patched, "w") as zout:
        for info in zin.infolist():
            zout.writestr(info, zin.read(info))
        zout.writestr(member, b"fake content")

    before = patched.read_bytes()
    d = AccountDictionary.load(patched)
    d.id_for("99999999")
    with pytest.raises(DictionaryError, match="macros, pictures, charts"):
        d.save(backup=False)
    assert patched.read_bytes() == before


# Scenario: the owner has added a notes column, set a column width, added a
# second sheet and put a cell comment on an account row.
# Protects: save() preserves all owner content that openpyxl can round-trip;
# none of it is stripped by the append-and-replace process.
# A failure means the user loses their custom annotations the first time an
# account is approved.
def test_save_keeps_the_owners_content(tmp_path):
    import openpyxl
    from openpyxl.comments import Comment

    path = tmp_path / "d.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Account Number", "Account ID", "Notes"])
    ws.append(["000012345", "ACCT1", "First customer"])
    ws.column_dimensions["A"].width = 25
    ws["A2"].comment = Comment("Opened 2023", "admin")
    ws2 = wb.create_sheet("Help")
    ws2["A1"] = "Keep this sheet"
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)

    d = AccountDictionary.load(path)
    d.id_for("99999999")
    d.save(backup=False)

    wb2 = openpyxl.load_workbook(path)
    ws = wb2.worksheets[0]
    # Notes column in the same row survived.
    assert ws.cell(row=2, column=3).value == "First customer"
    # Column width was preserved.
    assert ws.column_dimensions["A"].width == 25
    # Cell comment survived.
    assert ws["A2"].comment is not None
    # Second sheet and its content survived.
    assert any(s.title == "Help" for s in wb2.worksheets)
    assert wb2["Help"]["A1"].value == "Keep this sheet"
    wb2.close()


# ---------------------------------------------------------------------------
# Listing and removing accounts: entries(), is_same_as_an_id(), remove(), restore()
# ---------------------------------------------------------------------------

# Scenario: a dictionary with duplicate written forms, a custom ID, and
# the Entry dataclass.
# Protects: entries() returns file order with one entry per normalised number;
#   is_same_as_an_id catches ACCT-shaped and dictionary-style IDs; Entry's
#   number and account_id fields are hidden from repr.
# A failure means the tab lists duplicates, accepts an ID as an account
# number, or leaks account numbers into error messages or logs.
def test_entries_and_ids(tmp_path):
    rows = [
        ("000012345", "ACCT1"),   # row 2
        ("12345", "ACCT1"),       # row 3 — same account, different form
        ("000023456", "ACCT2"),   # row 4
        ("00034567", "CUST-7"),   # row 5 — custom ID style
    ]
    path = write_dictionary(tmp_path / "d.xlsx", rows)
    d = AccountDictionary.load(path)

    # entries() returns file order and deduplicates by normalised number.
    es = d.entries()
    assert len(es) == 3
    assert es[0].row == 2 and es[0].account_id == "ACCT1"
    assert es[1].row == 4 and es[1].account_id == "ACCT2"
    assert es[2].row == 5 and es[2].account_id == "CUST-7"

    # is_same_as_an_id catches ACCT-shaped text in any case.
    assert d.is_same_as_an_id("ACCT9")
    assert d.is_same_as_an_id("acct-009")
    # is_same_as_an_id catches custom ID styles already in the file.
    assert d.is_same_as_an_id("CUST-7")
    # An ordinary number is not an ID.
    assert not d.is_same_as_an_id("99999999")

    # repr of Entry hides number and account_id; row is visible.
    e = Entry(row=2, number="000012345", account_id="ACCT1")
    r = repr(e)
    assert "000012345" not in r
    assert "ACCT1" not in r
    assert "row=2" in r


# Scenario: the highest ACCT ID is removed and then another account is added.
# Protects: removed IDs are never given to another account, even after reload.
# A failure means two accounts share an ID in later scrub output.
def test_removed_id_is_never_given_again(tmp_path):
    path = write_dictionary(tmp_path / "accounts.xlsx", SAMPLE_ROWS)
    # Remove ACCT3 (the highest ID in the sample).
    d = AccountDictionary.load(path)
    acct3_row = next(e.row for e in d.entries() if e.account_id == "ACCT3")
    d.remove(acct3_row, backup=False)

    # After reload the next new ID must be ACCT4, not ACCT3 again.
    d2 = AccountDictionary.load(path)
    assert d2.id_for("99999999") == ("ACCT4", True)
    d2.save(backup=False)

    # Remove ACCT4; next must be ACCT5.
    d3 = AccountDictionary.load(path)
    acct4_row = next(e.row for e in d3.entries() if e.account_id == "ACCT4")
    d3.remove(acct4_row, backup=False)
    d4 = AccountDictionary.load(path)
    assert d4.id_for("88888888") == ("ACCT5", True)


# Scenario: a row has a Notes column, a cell comment, a hyperlink, a formula
# in an adjacent column, a side table behind a gap, and there is a second sheet.
# Protects: remove() clears the target row's own cells and nothing else:
#   the note value, comment and hyperlink are gone; a prefilled formula in the
#   same heading block is left; the side table and the second sheet are
#   untouched; other rows keep their row numbers.
# A failure means the user loses annotations on other rows, or notes from the
# removed row remain readable beside whatever account lands on that row next.
def test_remove_empties_only_that_row(tmp_path):
    import openpyxl
    path = tmp_path / "accounts.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    # Col 1: Account Number, 2: Account ID, 3: Notes, 4: Flags (formula col),
    # 5: (heading of only spaces, which counts as a gap), 6: Other (side table).
    ws.append(["Account Number", "Account ID", "Notes", "Flags", "  ", "Other"])
    ws.append(["00011111", "ACCT1", "note text", None, None, "side-data"])
    ws.append(["00022222", "ACCT2", "note2", None, None, "side2"])
    # Formula in D2 (Flags column — adjacent, so included in _table_columns).
    ws["D2"] = '=A2&"-ok"'
    # Comment on A2 and hyperlink on B2.
    from openpyxl.comments import Comment
    ws["A2"].comment = Comment("admin note", "admin")
    ws["B2"].hyperlink = "https://example.invalid"
    # Second sheet that must survive.
    ws2 = wb.create_sheet("Other info")
    ws2["A1"] = "Keep this"
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)

    d = AccountDictionary.load(path)
    target_row = next(e.row for e in d.entries() if e.account_id == "ACCT1")
    entry, bak = d.remove(target_row, backup=False)
    assert bak is None

    wb_after = openpyxl.load_workbook(path)
    ws_after = wb_after.worksheets[0]
    # Number, ID and note are cleared.
    assert ws_after.cell(row=target_row, column=1).value is None
    assert ws_after.cell(row=target_row, column=2).value is None
    assert ws_after.cell(row=target_row, column=3).value is None
    # Comment and hyperlink are cleared.
    assert ws_after["A2"].comment is None
    assert ws_after["B2"].hyperlink is None
    # Formula in D2 (Flags) is preserved — not in number/ID column.
    assert ws_after.cell(row=target_row, column=4).value is not None
    # Side table (column 6, beyond the empty-heading gap) is untouched.
    assert ws_after.cell(row=target_row, column=6).value == "side-data"
    # Row 3 (ACCT2) is unchanged and still at row 3.
    assert ws_after.cell(row=3, column=1).value == "00022222"
    assert ws_after.cell(row=3, column=2).value == "ACCT2"
    # Second sheet survived.
    assert wb_after["Other info"]["A1"].value == "Keep this"
    wb_after.close()


# Scenario: the same account number is listed on two rows with different
# written forms (000012345 and 12345, both ACCT1).
# Protects: remove() finds and empties both rows; entries() had listed it once.
# A failure means one written form of a removed account still matches documents.
def test_remove_takes_every_row_of_the_account(tmp_path):
    import openpyxl
    rows = [("000012345", "ACCT1"), ("12345", "ACCT1"), ("000023456", "ACCT2")]
    path = write_dictionary(tmp_path / "accounts.xlsx", rows)
    d = AccountDictionary.load(path)

    # entries() shows ACCT1 only once (first row).
    es = d.entries()
    assert sum(1 for e in es if e.account_id == "ACCT1") == 1
    target_row = next(e.row for e in es if e.account_id == "ACCT1")

    d.remove(target_row, backup=False)

    # Both rows of ACCT1 must be blank in the saved file.
    wb = openpyxl.load_workbook(path)
    ws = wb.worksheets[0]
    assert ws.cell(row=2, column=1).value is None   # 000012345 cleared
    assert ws.cell(row=3, column=1).value is None   # 12345 cleared
    # ACCT2 is unaffected.
    assert ws.cell(row=4, column=1).value == "000023456"
    wb.close()

    # Reloading sees only ACCT2.
    d2 = AccountDictionary.load(path)
    assert not d2.is_known("000012345")
    assert d2.is_known("000023456")


# Scenario: the last row is removed and then a new account is added.
# Protects: the new row has no stale note from the emptied row beside it.
# A failure means a removed account's notes end up associated with a new one.
def test_add_after_removing_the_last_row(tmp_path):
    import openpyxl
    path = tmp_path / "accounts.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Account Number", "Account ID", "Notes"])
    ws.append(["00011111", "ACCT1", "old important note"])
    ws.append(["00022222", "ACCT2", "note2"])
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)

    # Remove ACCT2 (the last row).
    d = AccountDictionary.load(path)
    last_entry = d.entries()[-1]
    d.remove(last_entry.row, backup=False)

    # Add a new account; it should not inherit the old note.
    d2 = AccountDictionary.load(path)
    d2.id_for("00033333")
    d2.save(backup=False)

    wb2 = openpyxl.load_workbook(path)
    ws2 = wb2.worksheets[0]
    # Find the new row (last non-blank row).
    new_row = max(
        r for r in range(2, ws2.max_row + 1)
        if ws2.cell(row=r, column=1).value is not None
    )
    # Notes column of the new row is empty.
    assert ws2.cell(row=new_row, column=3).value is None
    wb2.close()


# ---------------------------------------------------------------------------
# Helpers that set up refusal scenarios for test_remove_refusals.
# ---------------------------------------------------------------------------

def _merged_case(tmp_path):
    """Dictionary with a merged cell in a column of the account row.

    The Notes column is merged across rows 2 and 3 so that loading still
    succeeds (A and B are intact), but remove() finds the merge and refuses.
    """
    import openpyxl
    path = tmp_path / "accounts.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Account Number", "Account ID", "Notes"])
    ws.append(["00011111", "ACCT1", "note A"])
    ws.append(["00022222", "ACCT2", "note B"])
    # Merge the Notes column across both rows so C2 is in a merged range.
    ws.merge_cells("C2:C3")
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
    before = path.read_bytes()
    d = AccountDictionary.load(path)
    return d, 2, before, path


def _macro_case(tmp_path):
    """Dictionary with a macro member (xl/vbaProject.bin)."""
    plain = write_dictionary(tmp_path / "plain.xlsx", SAMPLE_ROWS)
    patched = tmp_path / "accounts.xlsx"
    with zipfile.ZipFile(plain) as zin, zipfile.ZipFile(patched, "w") as zout:
        for info in zin.infolist():
            zout.writestr(info, zin.read(info))
        zout.writestr("xl/vbaProject.bin", b"fake macro")
    before = patched.read_bytes()
    d = AccountDictionary.load(patched)
    return d, 2, before, patched


def _formula_other_row_case(tmp_path):
    """Dictionary where a different row's ID cell holds a formula."""
    base = write_dictionary(tmp_path / "base.xlsx",
                            [("00011111", "ACCT1"), ("00022222", "ACCT2")])
    patched = tmp_path / "accounts.xlsx"
    # Inject a formula with cached value into B3 so load() succeeds, but
    # reload after remove() (which strips cached values) fails.
    with zipfile.ZipFile(base) as zin, zipfile.ZipFile(patched, "w") as zout:
        for info in zin.infolist():
            data = zin.read(info)
            if info.filename.startswith("xl/worksheets/sheet"):
                data = re.sub(
                    rb'<c r="B3"[^>]*>.*?</c>',
                    b'<c r="B3" t="str"><f>CONCAT("ACCT","2")</f><v>ACCT2</v></c>',
                    data,
                    flags=re.DOTALL,
                )
            zout.writestr(info, data)
    before = patched.read_bytes()
    d = AccountDictionary.load(patched)  # succeeds because cached value "ACCT2"
    return d, 2, before, patched          # remove row 2 (ACCT1)


def _locked_case(tmp_path):
    """Dictionary with the Excel lock file present."""
    path = write_dictionary(tmp_path / "accounts.xlsx", SAMPLE_ROWS)
    before = path.read_bytes()
    d = AccountDictionary.load(path)
    lock_file_for(path).write_text("")   # simulate Excel opening it after load
    return d, 2, before, path


def _outside_edit_case(tmp_path):
    """Dictionary edited externally after loading."""
    path = write_dictionary(tmp_path / "accounts.xlsx", SAMPLE_ROWS)
    d = AccountDictionary.load(path)
    # Modify the file after loading so the stamp differs.
    write_dictionary(path, SAMPLE_ROWS + [("99999999", "ACCT9")])
    os.utime(path, ns=(1, 1))
    before = path.read_bytes()           # 'before' is AFTER the outside edit
    return d, 2, before, path


# Scenario: remove() is called but the file cannot be safely modified.
# Protects: a refused removal leaves the dictionary byte-for-byte unchanged
#   and creates no backup.
# A failure means a failed remove() corrupts the file or leaves a partial copy.
@pytest.mark.parametrize("prepare", [
    _merged_case, _macro_case, _formula_other_row_case,
    _locked_case, _outside_edit_case,
], ids=["merged", "macro", "formula-other-row", "locked", "outside-edit"])
def test_remove_refusals(tmp_path, prepare):
    d, row, before, path = prepare(tmp_path)
    with pytest.raises(DictionaryError):
        d.remove(row)
    assert path.read_bytes() == before
    assert not list(tmp_path.glob("*.backup-*"))


# Scenario: remove() is called with a row that holds no account.
# Protects: a clear error without touching the file.
# A failure means remove() silently does nothing, or crashes obscurely.
def test_remove_unknown_row(dictionary_path):
    d = AccountDictionary.load(dictionary_path)
    with pytest.raises(KeyError, match="no account in that row"):
        d.remove(999)


# Scenario: the LAST_ID_PROPERTY custom document property holds a non-integer.
# Protects: bogus values are treated as 0 so numbering still works correctly.
# A failure means a corrupted property prevents any account from being added.
@pytest.mark.parametrize("bad_value", ["abc", "-3", ""])
def test_last_id_property_ignores_nonsense(tmp_path, bad_value):
    import openpyxl
    from openpyxl.packaging.custom import StringProperty
    path = write_dictionary(tmp_path / "d.xlsx", SAMPLE_ROWS)
    wb = openpyxl.load_workbook(path)
    wb.custom_doc_props.append(StringProperty(name="Scrubber last ACCT number",
                                               value=bad_value))
    wb.save(path)
    # Highest ACCT in file is 3; the bogus property is ignored, so next is 4.
    d = AccountDictionary.load(path)
    assert d.id_for("99999999") == ("ACCT4", True)


# Scenario: restore() puts earlier bytes back and preserves the file mode.
# Protects: undo restores the dictionary byte-for-byte to its pre-removal state.
# A failure means undo silently corrupts the dictionary or widens its permissions.
def test_restore(tmp_path):
    path = write_dictionary(tmp_path / "accounts.xlsx", SAMPLE_ROWS)
    if sys.platform != "win32":
        os.chmod(path, 0o600)
    original_bytes = path.read_bytes()
    original_stamp = (path.stat().st_size, path.stat().st_mtime_ns)

    # Remove an account so the file changes.
    d = AccountDictionary.load(path)
    target_row = d.entries()[0].row
    d.remove(target_row, backup=False)
    after_remove_stamp = (path.stat().st_size, path.stat().st_mtime_ns)
    assert path.read_bytes() != original_bytes

    # restore() puts the original bytes back.
    new_stamp = restore(path, original_bytes, after_remove_stamp)
    assert path.read_bytes() == original_bytes
    assert new_stamp == (path.stat().st_size, path.stat().st_mtime_ns)
    if sys.platform != "win32":
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o600

    # restore() refuses if the file changed since the content was captured.
    write_dictionary(path, SAMPLE_ROWS + [("99999999", "ACCT9")])
    stale_stamp = (1, 1)                # wrong stamp
    with pytest.raises(DictionaryError, match="was changed since then"):
        restore(path, original_bytes, stale_stamp)
    # File is unchanged from the outside edit.
    assert ("99999999", "ACCT9") in read_dictionary(path)

    # restore() refuses with the Excel lock file present.
    current_stamp = (path.stat().st_size, path.stat().st_mtime_ns)
    lock_file_for(path).write_text("")
    with pytest.raises(DictionaryLockedError, match="open in Excel"):
        restore(path, original_bytes, current_stamp)
    lock_file_for(path).unlink()

    # restore() refuses when the file is read-only (POSIX only).
    if sys.platform != "win32" and os.getuid() != 0:
        os.chmod(path, 0o444)
        with pytest.raises(DictionaryError, match="read-only"):
            restore(path, original_bytes, current_stamp)
        os.chmod(path, 0o600)


# Scenario: the workbook holds a custom document property that is unrelated to
# the scrubber's own LAST_ID_PROPERTY (e.g. a "Project" or "Department" tag
# the owner added in Excel's Document Properties panel), and an account is then
# removed.
# Protects: remove() must not silently delete the owner's custom properties;
# it only writes LAST_ID_PROPERTY and must leave every other property intact.
# A failure means the user loses metadata they stored on the workbook, with no
# warning, the first time they remove an account from the page.
def test_remove_keeps_other_custom_properties(tmp_path):
    import openpyxl
    from openpyxl.packaging.custom import StringProperty

    path = tmp_path / "accounts.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Account Number", "Account ID"])
    ws.append(["00011111", "ACCT1"])
    ws.append(["00022222", "ACCT2"])
    # Add a custom property that belongs to the owner, not the scrubber.
    wb.custom_doc_props.append(StringProperty(name="Department", value="Finance"))
    wb.custom_doc_props.append(StringProperty(name="Project", value="Q4-2025"))
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)

    d = AccountDictionary.load(path)
    target_row = next(e.row for e in d.entries() if e.account_id == "ACCT1")
    d.remove(target_row, backup=False)

    # Reload and check that the owner's custom properties survived.
    wb2 = openpyxl.load_workbook(path)
    prop_names = wb2.custom_doc_props.names
    assert "Department" in prop_names, "owner's 'Department' property was lost after remove()"
    assert "Project" in prop_names, "owner's 'Project' property was lost after remove()"
    assert str(wb2.custom_doc_props["Department"].value) == "Finance"
    assert str(wb2.custom_doc_props["Project"].value) == "Q4-2025"
    # The scrubber's own property must also be there.
    assert "Scrubber last ACCT number" in prop_names
    wb2.close()


# Scenario: the last (and only) account in the dictionary is removed, leaving
# the file with the header row only, and then a new account is added.
# Protects: the LAST_ID_PROPERTY records the highest ID ever used, so after
# removing ACCT1 and reloading an empty dictionary the next new entry gets
# ACCT2, never ACCT1 again.  The new row also appears in the right place (row
# 2, right after the header) with no stale data from the old row beside it.
# A failure means the removed account's ID is handed to a new account, so old
# scrubbed copies that used ACCT1 would then refer to two different accounts.
def test_remove_all_entries_then_add(tmp_path):
    import openpyxl

    path = tmp_path / "accounts.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Account Number", "Account ID", "Notes"])
    ws.append(["00011111", "ACCT1", "original note"])
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)

    # Remove the only entry.
    d = AccountDictionary.load(path)
    target_row = d.entries()[0].row
    d.remove(target_row, backup=False)

    # The file now has the header and one blank data row.
    d2 = AccountDictionary.load(path)
    assert d2.entries() == [], "dictionary should be empty after removing the only entry"

    # Add a new account; must get ACCT2, not ACCT1.
    assert d2.id_for("00022222") == ("ACCT2", True)
    d2.save(backup=False)

    # The file should have exactly one data row (the new one) with no stale note.
    wb2 = openpyxl.load_workbook(path)
    ws2 = wb2.worksheets[0]
    # Find the first non-blank data row.
    new_row = next(
        (r for r in range(2, ws2.max_row + 1)
         if ws2.cell(row=r, column=1).value is not None),
        None
    )
    assert new_row is not None, "no data row was written after the add"
    assert ws2.cell(row=new_row, column=2).value == "ACCT2"
    # Notes column of the new row is empty (no stale data from the removed row).
    assert ws2.cell(row=new_row, column=3).value is None
    wb2.close()


# Scenario: a workbook laid out the owner's way: the columns start at B, the ID
# comes before the number, numbers are stored as numbers, and the rows are an
# Excel table with a filter, conditional formatting and a highlighted cell.
# Protects: removing an account clears its own row in the right columns only,
# and the table, filter and formatting are still there; adding works after it.
# A failure means the tab clears the wrong cells or takes the owner's layout
# apart.
def test_remove_in_an_excel_table(tmp_path):
    import openpyxl
    from openpyxl.formatting.rule import CellIsRule
    from openpyxl.styles import PatternFill
    from openpyxl.worksheet.table import Table

    path = tmp_path / "accounts.xlsx"
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    for row in (["side", "Account ID", "Account Number", "Owner"], [None, "ACCT1", 11122233, "Ann"],
                [None, "ACCT2", 22233344, "Bob"], [None, "ACCT3", 33344455, "Cid"]):
        sheet.append(row)
    sheet["A1"] = None  # the table starts at column B
    sheet["A3"] = "note outside the table"
    table = Table(displayName="Accounts", ref="B1:D4")
    sheet.add_table(table)
    yellow = PatternFill("solid", start_color="FFFF00", end_color="FFFF00")
    sheet["C3"].fill = yellow
    sheet.conditional_formatting.add("C2:C4", CellIsRule(operator="greaterThan", formula=["1"], fill=yellow))
    workbook.save(path)

    dictionary = AccountDictionary.load(path)
    dictionary.remove(3, backup=False)

    sheet = openpyxl.load_workbook(path).worksheets[0]
    assert [[cell.value for cell in row] for row in sheet.iter_rows(min_row=1, max_row=4)] == [
        [None, "Account ID", "Account Number", "Owner"], [None, "ACCT1", 11122233, "Ann"],
        ["note outside the table", None, None, None], [None, "ACCT3", 33344455, "Cid"]]
    kept = sheet.tables["Accounts"]
    assert kept.ref == "B1:D4" and kept.autoFilter.ref == "B1:D4"
    assert [str(area.sqref) for area in sheet.conditional_formatting] == ["C2:C4"]
    assert sheet["C3"].fill.start_color.rgb == "00FFFF00"

    # The next account goes below the table, not into the emptied row.
    dictionary = AccountDictionary.load(path)
    assert dictionary.id_for("0044455566") == ("ACCT4", True)
    dictionary.save(backup=False)
    sheet = openpyxl.load_workbook(path).worksheets[0]
    assert [sheet.cell(5, column).value for column in (2, 3)] == ["ACCT4", "0044455566"]


# Scenario: the dictionary is a macro workbook or template by name, but holds no
# macros; an account is added, then one is removed.
# Protects: both are refused before anything is written, with the reason, and
# such a file can still be read for a run.
# A failure means the only copy is saved as something Excel won't open.
@pytest.mark.parametrize("name", ["accounts.xlsm", "accounts.XLTX", "accounts.xltm"])
def test_only_xlsx_is_saved(tmp_path, name):
    path = write_dictionary(tmp_path / name, SAMPLE_ROWS)
    before = path.read_bytes()
    dictionary = AccountDictionary.load(path)
    assert dictionary.is_known("000012345")
    with pytest.raises(DictionaryError, match="not an .xlsx file"):
        dictionary.remove(2)
    dictionary.id_for("55566677")
    with pytest.raises(DictionaryError, match="not an .xlsx file"):
        dictionary.save()
    assert path.read_bytes() == before
    assert not list(tmp_path.glob("*.backup-*")) and not list(tmp_path.glob(".*.saving-*"))


# Scenario: the workbook has a newer Excel feature that openpyxl drops when it
# saves: a part of its own, or an extension list inside a sheet (here a dropdown
# list with values from another sheet, also with a prefix on the tag).
# Protects: adding and removing are refused before anything is written, and the
# file can still be read for a run.
# A failure means the owner's dropdowns, comments or buttons silently vanish the
# first time the page changes the dictionary.
@pytest.mark.parametrize("part", [
    "xl/threadedComments/threadedComment1.xml", "xl/slicers/slicer1.xml", "xl/timelines/timeline1.xml",
    "xl/activeX/activeX1.xml", "xl/ctrlProps/ctrlProp1.xml", "xl/richData/rdrichvalue.xml",
    "xl/connections.xml", "xl/queryTables/queryTable1.xml", "xl/metadata.xml",
    b"<extLst><ext uri='{CCE6A557}'/></extLst>", b"<x:extLst xmlns:x='urn:x'/>"])
def test_features_lost_on_save_are_refused(tmp_path, part):
    plain = write_dictionary(tmp_path / "plain.xlsx", SAMPLE_ROWS)
    path = tmp_path / "accounts.xlsx"
    with zipfile.ZipFile(plain) as source, zipfile.ZipFile(path, "w") as target:
        for info in source.infolist():
            data = source.read(info)
            if isinstance(part, bytes) and info.filename == "xl/worksheets/sheet1.xml":
                data = data.replace(b"</worksheet>", part + b"</worksheet>")
            target.writestr(info, data)
        if isinstance(part, str):
            target.writestr(part, "<x/>")
    before = path.read_bytes()

    dictionary = AccountDictionary.load(path)
    assert dictionary.is_known("000012345")
    with pytest.raises(DictionaryError, match="would be lost"):
        dictionary.remove(2)
    dictionary.id_for("55566677")
    with pytest.raises(DictionaryError, match="would be lost"):
        dictionary.save()
    assert path.read_bytes() == before
    assert not list(tmp_path.glob("*.backup-*"))


# Scenario: a workbook with what Excel adds to ordinary files (a people list
# without comments, a label), a normal comment, a dropdown list with typed
# values, and a note that contains the text "<extLst>".
# Protects: ordinary workbooks can still be changed from the page.
# A failure means the tab refuses dictionaries that would lose nothing.
def test_ordinary_workbook_is_not_refused(tmp_path):
    import openpyxl
    from openpyxl.comments import Comment
    from openpyxl.worksheet.datavalidation import DataValidation

    plain, path = tmp_path / "plain.xlsx", tmp_path / "accounts.xlsx"
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    for row in (["Account Number", "Account ID", "Note"], *[[*row, "<extLst>"] for row in SAMPLE_ROWS]):
        sheet.append(row)
    sheet["A3"].comment = Comment("keep", "owner")
    choices = DataValidation(type="list", formula1='"open,closed"')
    choices.add("C2:C4")
    sheet.add_data_validation(choices)
    workbook.save(plain)
    with zipfile.ZipFile(plain) as source, zipfile.ZipFile(path, "w") as target:
        for info in source.infolist():
            target.writestr(info, source.read(info))
        target.writestr("xl/persons/person.xml", "<x/>")
        target.writestr("customXml/item1.xml", "<x/>")

    AccountDictionary.load(path).remove(2, backup=False)

    sheet = openpyxl.load_workbook(path).worksheets[0]
    assert sheet["A3"].comment.text == "keep" and sheet["C3"].value == "<extLst>"
    assert [str(rule.sqref) for rule in sheet.data_validations.dataValidation] == ["C2:C4"]
