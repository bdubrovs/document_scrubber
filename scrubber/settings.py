"""
Loads and checks the app settings file (settings.ini).

WHERE IT SITS
    cli.py calls load_settings() once at start-up. Every other module receives
    the resulting Settings object; nothing else reads the file.

DATA FLOW
    settings.ini (or the --settings file)
      -> configparser reads [section] key = value lines
      -> each value is checked and converted by a small parser function
      -> command-line overrides replace individual values
      -> a frozen Settings object is returned

KEY RULES
    * A misspelled section or key, or a bad value, stops the run with a
      SettingsError that names the setting. Nothing is scrubbed first.
    * Relative paths in the file are resolved from the settings file's own
      folder, so the tool works from any current directory. Relative paths
      given on the command line are resolved from the current directory.
    * Missing keys fall back to DEFAULTS, so an old settings.ini keeps working
      when new settings are added.
"""

from __future__ import annotations

import configparser
import os
import re
import shutil
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable, Dict, Optional

from scrubber.detectors import LETTERED_POLICIES

# The project folder (the one holding settings.example.ini).
PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SETTINGS_FILE = PROJECT_ROOT / "settings.ini"
EXAMPLE_SETTINGS_FILE = PROJECT_ROOT / "settings.example.ini"

VALID_MODES = ("dictionary", "last3")


class SettingsError(Exception):
    """A settings file is missing, unreadable, or holds a bad value.

    The message always names the file and, when possible, the [section] and
    key, so the user can find the line to fix.
    """


@dataclass(frozen=True)
class Settings:
    """Every setting the scrubber uses, already checked and converted.

    Frozen so no part of the program can change a setting halfway through a
    run. Use dataclasses.replace() to build a changed copy (the CLI does this
    for command-line overrides).
    """

    settings_file: Path          # which file these values came from
    dictionary: Path             # Excel account dictionary
    output_folder: Path          # where scrubbed copies are written
    mode: str                    # "dictionary" or "last3"
    account_keywords: tuple      # words that mark a number as an account number
    exclude_keywords: tuple      # words that mean "this number is not an account"
    min_digits: int              # shortest new account number
    max_digits: int              # longest new account number
    new_id_prefix: str           # prefix for IDs when the dictionary is empty
    new_id_digits: int           # digit width for IDs when the dictionary is empty
    backup_dictionary: bool      # back up the dictionary before adding rows
    ssn_replacement: str         # text that replaces every SSN
    ssn_keywords: tuple          # words that mark a 9-digit number as an SSN
    show_originals: bool         # print full original numbers in the report
    review_numbers: bool = True  # list long numbers left unchanged, for review
    with_letters: str = "review"  # new account numbers with letters: see LETTERED_POLICIES


# ---------------------------------------------------------------------------
# Value parsers. Each takes the raw text from the file and returns the
# converted value, or raises ValueError with a short reason.
# ---------------------------------------------------------------------------

def _parse_text(raw: str) -> str:
    """Return the trimmed text; empty text is not allowed."""
    value = raw.strip()
    if not value:
        raise ValueError("must not be empty")
    return value


def _parse_keywords(raw: str) -> tuple:
    """Split a comma-separated list into lower-case words; at least one."""
    words = tuple(w.strip().lower() for w in raw.split(",") if w.strip())
    if not words:
        raise ValueError("must list at least one word")
    return words


def _parse_optional_keywords(raw: str) -> tuple:
    """Like _parse_keywords, but an empty list is allowed."""
    return tuple(w.strip().lower() for w in raw.split(",") if w.strip())


def _parse_bool(raw: str) -> bool:
    """Accept yes/no, true/false, on/off, 1/0 (any case)."""
    value = raw.strip().lower()
    if value in ("yes", "true", "on", "1"):
        return True
    if value in ("no", "false", "off", "0"):
        return False
    raise ValueError("must be yes or no")


def _int_between(low: int, high: int) -> Callable[[str], int]:
    """Build a parser for a whole number in the range low..high."""

    def parse(raw: str) -> int:
        try:
            value = int(raw.strip())
        except ValueError:
            raise ValueError("must be a whole number") from None
        if not low <= value <= high:
            raise ValueError(f"must be between {low} and {high}")
        return value

    return parse


def _parse_mode(raw: str) -> str:
    """Only the two known modes are allowed."""
    value = raw.strip().lower()
    if value not in VALID_MODES:
        raise ValueError(f"must be one of: {', '.join(VALID_MODES)}")
    return value


def _parse_with_letters(raw: str) -> str:
    """How new account numbers with letters are found (LETTERED_POLICIES)."""
    value = raw.strip().lower()
    if value not in LETTERED_POLICIES:
        raise ValueError(f"must be one of: {', '.join(LETTERED_POLICIES)}")
    return value


def _parse_ssn_replacement(raw: str) -> str:
    """The SSN replacement must have no digits.

    Why: a replacement containing digits could itself look like an SSN, so
    scrubbing an already-scrubbed file would change it again.
    """
    value = _parse_text(raw)
    if any(ch.isdigit() for ch in value):
        raise ValueError("must not contain digits")
    return value


def _parse_id_prefix(raw: str) -> str:
    """Letters first, then letters, '_' or '-'; no digits (they'd blur into the number)."""
    value = raw.strip()
    if not re.fullmatch(r"[A-Za-z][A-Za-z_-]{0,9}", value):
        raise ValueError("must be 1-10 letters (may include _ or -), starting with a letter")
    return value


# The schema: every allowed [section] / key, its parser, and its default.
# Settings field names are listed alongside so one table drives everything.
_SCHEMA: Dict[str, Dict[str, tuple]] = {
    "paths": {
        "dictionary": ("dictionary", _parse_text, "data/accounts.xlsx"),
        "output_folder": ("output_folder", _parse_text, "data/scrubbed"),
    },
    "accounts": {
        "mode": ("mode", _parse_mode, "dictionary"),
        "keywords": ("account_keywords", _parse_keywords, "account, acct, a/c, routing"),
        "exclude_keywords": (
            "exclude_keywords",
            _parse_optional_keywords,
            "phone, tel, fax, zip, date, amount, invoice",
        ),
        "min_digits": ("min_digits", _int_between(4, 30), "6"),
        "max_digits": ("max_digits", _int_between(4, 30), "17"),
        "with_letters": ("with_letters", _parse_with_letters, "review"),
        "new_id_prefix": ("new_id_prefix", _parse_id_prefix, "ACC"),
        "new_id_digits": ("new_id_digits", _int_between(1, 9), "3"),
        "backup_dictionary": ("backup_dictionary", _parse_bool, "yes"),
    },
    "ssn": {
        "replacement": ("ssn_replacement", _parse_ssn_replacement, "XXX-XX-XXXX"),
        "keywords": ("ssn_keywords", _parse_keywords, "ssn, social security, ss#, ss no"),
    },
    "report": {
        "show_originals": ("show_originals", _parse_bool, "no"),
        "review_numbers": ("review_numbers", _parse_bool, "yes"),
    },
}

# Settings fields that hold paths (resolved relative to the settings file).
_PATH_FIELDS = ("dictionary", "output_folder")


def ensure_settings_file(path: Path = DEFAULT_SETTINGS_FILE,
                         example: Path = EXAMPLE_SETTINGS_FILE) -> bool:
    """Create the settings file from the example if it doesn't exist yet.

    Returns True when a new file was created (the CLI tells the user), False
    when the file was already there. Raises SettingsError if neither the
    settings file nor the example exists.
    """
    if path.exists():
        return False
    if not example.exists():
        raise SettingsError(f"{path}: not found, and no {example.name} to copy it from")
    shutil.copyfile(example, path)
    return True


def full_path(path) -> Path:
    """An absolute path with "~" expanded and symlinks resolved.

    os.path.abspath runs first because on Windows, Python 3.9's
    Path.resolve() leaves a relative path relative when the file doesn't
    exist yet (fixed in Python 3.10). Path checks compare these, so they
    must always be absolute.
    """
    return Path(os.path.abspath(Path(path).expanduser())).resolve()


def load_settings(path: Path, overrides: Optional[dict] = None) -> Settings:
    """Read, check and convert a settings file, then apply overrides.

    path       the settings file to read; it must exist.
    overrides  optional {field_name: value} from the command line, already
               converted (paths as Path, booleans as bool). None values are
               ignored, so the CLI can pass every flag whether set or not.

    Raises SettingsError on any problem. Never returns half-checked settings.
    """
    path = full_path(path)
    if not path.is_file():
        raise SettingsError(f"{path}: settings file not found")

    # interpolation=None so a '%' in a value is just a character.
    # Inline '#' comments need a space before them, so "ss#" stays a keyword.
    parser = configparser.ConfigParser(interpolation=None, inline_comment_prefixes=("#",))
    try:
        with open(path, encoding="utf-8") as handle:
            parser.read_file(handle)
    except (configparser.Error, UnicodeDecodeError) as exc:
        raise SettingsError(f"{path}: cannot be read as a settings file ({type(exc).__name__})") from None

    # Reject anything the schema doesn't know: a typo would otherwise be
    # silently ignored and the default used instead.
    for section in parser.sections():
        if section not in _SCHEMA:
            raise SettingsError(f"{path}: unknown section [{section}]")
        for key in parser[section]:
            if key not in _SCHEMA[section]:
                raise SettingsError(f"{path}: unknown setting [{section}] {key}")

    values = {}
    for section, keys in _SCHEMA.items():
        for key, (field, parse, default) in keys.items():
            raw = parser.get(section, key, fallback=default)
            try:
                values[field] = parse(raw)
            except ValueError as exc:
                raise SettingsError(f"{path}: [{section}] {key} {exc}") from None

    # Paths in the file are relative to the file's folder, not the current dir.
    for field in _PATH_FIELDS:
        candidate = Path(values[field]).expanduser()
        values[field] = candidate if candidate.is_absolute() else full_path(path.parent / candidate)

    settings = Settings(settings_file=path, **values)

    # Command-line overrides win. Paths are resolved from the current folder.
    if overrides:
        changes = {k: v for k, v in overrides.items() if v is not None}
        for field in _PATH_FIELDS:
            if field in changes:
                changes[field] = full_path(changes[field])
        if "mode" in changes:
            try:
                changes["mode"] = _parse_mode(changes["mode"])
            except ValueError as exc:
                raise SettingsError(f"--mode {exc}") from None
        settings = replace(settings, **changes)

    if settings.min_digits > settings.max_digits:
        raise SettingsError(f"{path}: [accounts] min_digits must not be larger than max_digits")
    return settings
