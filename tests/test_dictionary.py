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

import pytest

from scrubber.dictionary import (
    AccountDictionary,
    DictionaryError,
    DictionaryLockedError,
    lock_file_for,
    normalize_account,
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
    assert d.id_for(raw) == ("ACC001", False)
    assert d.new_rows == []


# Scenario: numbers stored as Excel numbers (leading zeros already lost).
# Protects: 12345 in the file still matches 000012345 in a document.
# A failure means dictionaries typed into Excel don't match anything.
def test_numeric_cells_match(tmp_path):
    path = write_dictionary(tmp_path / "d.xlsx", [(12345, "ACC001"), (23456.0, "ACC002")])
    d = AccountDictionary.load(path)
    assert d.id_for("000012345") == ("ACC001", False)
    assert d.id_for("23456") == ("ACC002", False)


# Scenario: two new numbers, one of them seen twice.
# Protects: new IDs continue the sequence; one number gets one ID.
# A failure means duplicate or colliding IDs.
def test_new_ids_continue_sequence(dictionary_path):
    d = AccountDictionary.load(dictionary_path)
    assert d.id_for("000099999") == ("ACC004", True)
    assert d.id_for("0000-99999") == ("ACC004", True)  # still flagged as new this run
    assert d.id_for("555666777") == ("ACC005", True)
    assert d.is_known("99999")
    assert d.new_rows == [("000099999", "ACC004"), ("555666777", "ACC005")]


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
    assert read_dictionary(dictionary_path) == SAMPLE_ROWS + [("000099999", "ACC004")]
    # Reloading sees the new row as known.
    assert AccountDictionary.load(dictionary_path).id_for("99999") == ("ACC004", False)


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
    path = write_dictionary(tmp_path / "d.xlsx", [("1111111", "ACC001"), (None, None), ("2222222", "ACC002")])
    d = AccountDictionary.load(path)
    d.id_for("3333333")
    d.save(backup=False)
    assert read_dictionary(path)[-1] == ("3333333", "ACC003")


# Scenario: an empty dictionary (headers only).
# Protects: new IDs use the settings prefix and width.
# A failure means a crash on an empty dictionary.
def test_empty_dictionary_uses_settings_prefix(tmp_path):
    path = write_dictionary(tmp_path / "d.xlsx", [])
    d = AccountDictionary.load(path, new_id_prefix="CUST", new_id_digits=5)
    assert d.id_for("12345678") == ("CUST00001", True)


# Scenario: the only ID in the file has no digits ("SPECIAL").
# Protects: new IDs fall back to the settings prefix and width.
# A failure means a crash or odd IDs when the dictionary has no pattern.
def test_ids_without_digits_fall_back_to_settings(tmp_path):
    path = write_dictionary(tmp_path / "d.xlsx", [("1111111", "SPECIAL")])
    d = AccountDictionary.load(path, new_id_prefix="ACC", new_id_digits=3)
    assert d.id_for("2222222") == ("ACC001", True)


# Scenario: IDs out of order (ACC003 above ACC002).
# Protects: new IDs continue after the HIGHEST number with that prefix.
# A failure means a new ID duplicates an existing one.
def test_new_id_skips_ids_with_other_prefix(tmp_path):
    # Last patterned ID is ACC002; X003 exists with another prefix.
    path = write_dictionary(tmp_path / "d.xlsx", [("1111111", "ACC003"), ("2222222", "ACC002")])
    d = AccountDictionary.load(path)
    assert d.id_for("3333333") == ("ACC004", True)


# Scenario: a dictionary with mistakes.
# Protects: problems stop the run with the rows named and the number masked.
# A failure means a broken dictionary silently gives wrong IDs.
@pytest.mark.parametrize("rows, headers, message", [
    ([("1111111", "ACC001"), ("01111111", "ACC002")], None, "rows 2 and 3 give the account ending 111 two different IDs"),
    ([("1111111", "ACC001"), ("2222222", "ACC001")], None, "rows 2 and 3 both use ID ACC001"),
    ([("1111111", None)], None, "row 2 has only one of number and ID"),
    ([(None, "ACC001")], None, "row 2 has only one of number and ID"),
    ([("n/a", "ACC001")], None, "row 2 Account Number has no digits"),
    ([("1111111", "ACC001")], ("Number", "ID"), "needs columns 'Account Number' and 'Account ID'"),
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
    path = write_dictionary(tmp_path / "d.xlsx", [("1111111", "ACC001"), (1111111, "ACC001")])
    assert AccountDictionary.load(path).id_for("1111111") == ("ACC001", False)


# Scenario: header columns in a different order, with odd spacing/case.
# Protects: columns are found by name, not position.
# A failure means a reordered dictionary is read backwards.
def test_columns_found_by_name(tmp_path):
    path = write_dictionary(tmp_path / "d.xlsx", [("Notes", "ACC009", "4444444")],
                            headers=("Comment", " ACCOUNT ID ", "account number"))
    d = AccountDictionary.load(path)
    assert d.id_for("4444444") == ("ACC009", False)
    d.id_for("5555555")
    d.save(backup=False)
    assert read_dictionary(path)[-1] == (None, "ACC010", "5555555")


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
    assert d.id_for("99999999") == ("ACC004", True)
    d.save(backup=False)
    assert read_dictionary(fixed) == SAMPLE_ROWS + [("99999999", "ACC004")]


# Scenario: someone edits and saves the dictionary while a run is going.
# Protects: the run refuses to save rather than overwrite their edit.
# A failure means a person's change to the dictionary is lost.
def test_refuses_save_after_outside_edit(tmp_path):
    import os
    path = write_dictionary(tmp_path / "d.xlsx", SAMPLE_ROWS)
    d = AccountDictionary.load(path)
    d.id_for("99999999")
    write_dictionary(path, SAMPLE_ROWS + [("000045678", "ACC009")])
    os.utime(path, ns=(1, 1))
    with pytest.raises(DictionaryError, match="changed while the run"):
        d.save(backup=False)
    assert ("000045678", "ACC009") in read_dictionary(path)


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
    assert read_dictionary(dictionary_path) == SAMPLE_ROWS + [("99999999", "ACC004")]


# Scenario: two runs read the dictionary, then both save, one after the
# other (the lock lets each save run alone).
# Protects: the second save sees the first one's change and refuses, so
# no new row is lost and no ID is handed out twice.
# A failure means the later run overwrites the earlier run's rows.
def test_second_of_two_runs_refuses(dictionary_path):
    first, second = (AccountDictionary.load(dictionary_path) for _ in range(2))
    assert first.id_for("99999999") == ("ACC004", True)
    assert second.id_for("88888888") == ("ACC004", True)
    first.save(backup=False)
    with pytest.raises(DictionaryError, match="changed while the run"):
        second.save(backup=False)
    assert read_dictionary(dictionary_path) == SAMPLE_ROWS + [("99999999", "ACC004")]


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


# Scenario: the shipped accounts.template.xlsx, used as is and filled in.
# Protects: the template loads as an empty dictionary, and once rows are
# typed into it (number column is text, so zeros stay) they are used and
# new rows are appended after them.
# A failure means users who start from the template get a broken dictionary.
def test_template_loads_empty_and_filled(tmp_path):
    import shutil

    import openpyxl

    from scrubber.settings import PROJECT_ROOT

    template = PROJECT_ROOT / "accounts.template.xlsx"
    copy = tmp_path / "accounts.xlsx"
    shutil.copyfile(template, copy)
    assert AccountDictionary.load(copy).id_for("000012345") == ("ACC001", True)

    workbook = openpyxl.load_workbook(copy)
    sheet = workbook.worksheets[0]
    assert sheet.cell(row=2, column=1).number_format == "@"
    sheet["A2"], sheet["B2"] = "000012345", "ACC001"
    sheet["A3"], sheet["B3"] = "000023456", "ACC002"
    workbook.save(copy)

    d = AccountDictionary.load(copy)
    assert d.id_for("12345") == ("ACC001", False)
    assert d.id_for("000099999") == ("ACC003", True)
    d.save(backup=False)
    filled = [row for row in read_dictionary(copy) if any(row)]
    assert filled == [("000012345", "ACC001"), ("000023456", "ACC002"), ("000099999", "ACC003")]
