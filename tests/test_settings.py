"""
WHAT IS UNDER TEST
    scrubber/settings.py: reading, checking and overriding settings.ini.

HOW IT WORKS
    Each test writes a small settings file into pytest's tmp_path and loads
    it. No test touches the real project settings.ini.
"""

from __future__ import annotations

import os

import pytest

from scrubber.settings import (
    EXAMPLE_SETTINGS_FILE,
    SettingsError,
    ensure_settings_file,
    full_path,
    load_settings,
)


# Scenario: an empty settings file.
# Protects: every setting has a working default.
# A failure means a fresh install could crash or behave differently from the
# documented defaults.
def test_empty_file_gives_documented_defaults(settings_file, tmp_path):
    s = load_settings(settings_file(""))
    assert s.mode == "dictionary"
    assert s.dictionary == (tmp_path / "data/accounts.xlsx").resolve()
    assert s.output_folder == (tmp_path / "data/scrubbed").resolve()
    assert s.account_keywords == ("account", "acct", "a/c", "routing")
    assert "phone" in s.exclude_keywords
    assert (s.min_digits, s.max_digits) == (6, 17)
    assert s.backup_dictionary is True
    assert s.ssn_replacement == "XXX-XX-XXXX"
    assert "ss#" in s.ssn_keywords
    assert s.show_originals is False


# Scenario: a settings file written for an older version still sets
# new_id_prefix / new_id_digits (the user's own settings.ini does).
# Protects: those retired settings still load, even with values the old
# checks refused, and change nothing.
# A failure means an upgrade stops every run with "unknown setting".
@pytest.mark.parametrize("value", ["ACC", "9AB"])
def test_retired_id_settings_still_load(settings_file, value):
    s = load_settings(settings_file(
        f"[accounts]\nnew_id_prefix = {value}\nnew_id_digits = 3\n"))
    assert s.mode == "dictionary"
    assert not hasattr(s, "new_id_prefix") and not hasattr(s, "new_id_digits")


# Scenario: the shipped example file is loaded as-is.
# Protects: the example file itself is valid and matches the defaults.
# A failure means the first run (which copies the example) would fail.
def test_example_file_is_valid():
    s = load_settings(EXAMPLE_SETTINGS_FILE)
    assert s.mode == "dictionary"
    assert s.ssn_replacement == "XXX-XX-XXXX"


# Scenario: a file that sets every kind of value.
# Protects: values in the file replace the defaults and are converted.
# A failure means user edits to settings.ini are ignored or misread.
def test_values_from_file_are_used(settings_file, tmp_path):
    # An absolute path on this OS ("/abs/..." has no drive letter on Windows).
    absolute = (tmp_path / "elsewhere" / "dict.xlsx").resolve()
    s = load_settings(settings_file(
        f"[paths]\ndictionary = {absolute}\noutput_folder = out\n"
        "[accounts]\nmode = LAST3\nkeywords = Acct , Customer No\nmin_digits = 8\n"
        "max_digits = 12\nbackup_dictionary = no   # inline comment\n"
        "[ssn]\nreplacement = [SSN REMOVED]\n"
        "[report]\nshow_originals = yes\n"
    ))
    assert s.dictionary == absolute
    assert s.output_folder == (tmp_path / "out").resolve()
    assert s.mode == "last3"
    assert s.account_keywords == ("acct", "customer no")
    assert (s.min_digits, s.max_digits) == (8, 12)
    assert s.backup_dictionary is False
    assert s.ssn_replacement == "[SSN REMOVED]"
    assert s.show_originals is True


# Scenario: misspelled section, misspelled key, and bad values.
# Protects: mistakes stop the run and name the setting.
# A failure means a typo is silently ignored and a default used instead.
@pytest.mark.parametrize("text, expected", [
    ("[acounts]\nmode = last3\n", "unknown section [acounts]"),
    ("[accounts]\nmdoe = last3\n", "unknown setting [accounts] mdoe"),
    ("[accounts]\nmode = alais\n", "[accounts] mode must be one of"),
    ("[accounts]\nmin_digits = -1\n", "[accounts] min_digits must be between"),
    ("[accounts]\nmin_digits = six\n", "[accounts] min_digits must be a whole number"),
    ("[accounts]\nmin_digits = 10\nmax_digits = 8\n", "min_digits must not be larger"),
    ("[accounts]\nkeywords = , ,\n", "[accounts] keywords must list at least one word"),
    ("[accounts]\nbackup_dictionary = maybe\n", "must be yes or no"),
    ("[ssn]\nreplacement = 000-00-0000\n", "[ssn] replacement must not contain digits"),
    ("[ssn]\nreplacement =\n", "[ssn] replacement must not be empty"),
    ("not an ini file", "cannot be read"),
])
def test_bad_settings_are_rejected(settings_file, text, expected):
    with pytest.raises(SettingsError, match=expected.replace("[", r"\[").replace("]", r"\]")):
        load_settings(settings_file(text))


# Scenario: an empty list of exclude keywords.
# Protects: exclude_keywords is the one list allowed to be empty.
# A failure means users cannot turn the exclude list off.
def test_exclude_keywords_may_be_empty(settings_file):
    assert load_settings(settings_file("[accounts]\nexclude_keywords =\n")).exclude_keywords == ()


# Scenario: settings path doesn't exist.
# Protects: a clear error instead of silently using defaults.
# A failure means --settings typos go unnoticed.
def test_missing_settings_file(tmp_path):
    with pytest.raises(SettingsError, match="settings file not found"):
        load_settings(tmp_path / "nope.ini")


# Scenario: command-line overrides on top of a file.
# Protects: flags win; None means "not given"; CLI paths resolve from the
# current directory.
# A failure means --dictionary/--out/--mode/--show-originals are ignored.
def test_overrides_win(settings_file, tmp_path, monkeypatch):
    path = settings_file("[accounts]\nmode = dictionary\n")
    monkeypatch.chdir(tmp_path)
    s = load_settings(path, {"dictionary": "other.xlsx", "mode": "last3",
                             "show_originals": True, "output_folder": None})
    assert s.dictionary == (tmp_path / "other.xlsx").resolve()
    assert s.mode == "last3"
    assert s.show_originals is True
    assert s.output_folder == (tmp_path / "data/scrubbed").resolve()


# Scenario: --mode with a bad value.
# Protects: overrides are checked like file values.
# A failure means an invalid mode reaches the scrubber.
def test_bad_mode_override(settings_file):
    with pytest.raises(SettingsError, match="--mode must be one of"):
        load_settings(settings_file(""), {"mode": "everything"})


# Scenario: running from a different current folder.
# Protects: relative paths in the file are read from the file's own folder.
# A failure means the tool finds the wrong dictionary depending on where it
# was started from.
def test_relative_paths_use_settings_folder(settings_file, tmp_path, monkeypatch):
    path = settings_file("[paths]\ndictionary = sub/d.xlsx\n")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    assert load_settings(path).dictionary == (tmp_path / "sub/d.xlsx").resolve()


# Scenario: first run, settings.ini missing but the example exists.
# Protects: the example is copied once and never overwrites user edits.
# A failure means a first run fails, or a user's settings get replaced.
def test_ensure_settings_file_copies_once(tmp_path):
    target = tmp_path / "settings.ini"
    example = tmp_path / "settings.example.ini"
    example.write_text("[accounts]\nmode = last3\n")
    assert ensure_settings_file(target, example) is True
    target.write_text("[accounts]\nmode = dictionary\n")
    assert ensure_settings_file(target, example) is False
    assert "dictionary" in target.read_text()


# Scenario: neither settings.ini nor the example exists.
# Protects: a clear error message.
# A failure means a confusing crash on a broken install.
def test_ensure_settings_file_without_example(tmp_path):
    with pytest.raises(SettingsError, match="no settings.example.ini"):
        ensure_settings_file(tmp_path / "settings.ini", tmp_path / "settings.example.ini")


# Scenario: a relative path to a file that doesn't exist yet, with
# Path.resolve() behaving as on Windows with Python 3.9 (it returns such a
# path unchanged, still relative).
# Protects: full_path() still returns an absolute path, so path checks
# (output vs input vs dictionary) compare like with like.
# A failure means a protection check could miss a clash on Windows.
def test_full_path_absolute_even_if_resolve_is_lazy(tmp_path, monkeypatch):
    from pathlib import Path

    real_resolve = Path.resolve

    def lazy_resolve(self, strict=False):
        return self if not self.is_absolute() and not self.exists() else real_resolve(self)

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(Path, "resolve", lazy_resolve)
    assert not Path("missing.xlsx").resolve().is_absolute()  # the old behaviour
    assert full_path("missing.xlsx") == real_resolve(tmp_path) / "missing.xlsx"
