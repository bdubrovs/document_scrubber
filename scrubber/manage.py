"""
The rules behind the page's Dictionary tab: list, search, add, remove, undo.

WHERE IT SITS
    Called only by ui.py: for /api/dictionary/* routes, and to check a newly
    chosen dictionary before the Settings tab saves its path (open_file).
    confirm.py uses check_id(), so an ID typed on the Scrub tab follows the
    same rules.

DATA FLOW
    Every route call opens the dictionary from disk, verifies the caller's
    version token matches the file on disk, runs one operation (find, add,
    remove, or undo), and returns a typed result that ui.py converts to JSON.
    No data is kept between calls; the caller echoes the version back on each
    write to detect concurrent changes from another browser tab or a Scrub run.

KEY RULES
    * Errors never hold a number. check_number and check_id raise NotAccepted with a
      message that names the problem without quoting what was typed, so
      nothing a user typed ever reaches a log line or error display.
    * Search text and numbers are never logged or stored in an error message.
    * Rows are named by their Excel row number, not list position, so the
      correct row is cleared even if entries were added above it since the
      list was shown.
    * Undo holds the whole file's bytes in process memory only; nothing is
      written to disk until undo_removal is called, and the bytes are
      discarded when the Undo object is garbage-collected.
"""

from __future__ import annotations

import hashlib
import re
import secrets
from dataclasses import dataclass, field
from pathlib import Path
from typing import AbstractSet, List, Optional, Tuple

from scrubber.detectors import (
    account_chars,
    account_key,
    digits_only,
    has_letters,
    is_valid_ssn,
    normalize_separators,
)
from scrubber.dictionary import (
    AccountDictionary,
    DictionaryError,
    Entry,
    has_note,
    looks_like_new_id,
    restore,
)
from scrubber.settings import Settings, full_path

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

# Hard upper bound for /api/dictionary/list search text (characters).
MAX_SEARCH = 100

# Hard upper bound for a typed account number (characters).
MAX_TYPED = 60

# Fewest significant digits an account number must contain.
MIN_DIGITS = 4

# Most alphanumeric characters (letters + digits) an account number may have.
MAX_CHARS = 30

# Most characters, and most digits, an ID typed by a person may have. With at
# most 8 digits it can't hold a whole SSN; check_id also looks for approved SSNs
# without their zeros at the start.
MAX_ID = 30
MAX_ID_DIGITS = 8

# An ID typed by a person: it starts with a letter (so Excel never reads it as
# a formula or a number); single dashes or underscores may join its parts.
# No spaces: a number next to the ID in a document would seem part of it.
_OWN_ID = re.compile(r"[A-Za-z][A-Za-z0-9]*(?:[-_][A-Za-z0-9]+)*")

# Matches an SSN written as ddd-dd-dddd or ddd dd dddd.
_SSN_FORMAT = re.compile(r"\d{3}([- ])\d{2}\1\d{4}")

# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------


class NotAccepted(Exception):
    """What was typed or sent cannot be used (maps to HTTP 400)."""


class OutOfDate(Exception):
    """The page shows an older version of the dictionary (maps to HTTP 409)."""


# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Undo:
    """Everything needed to put a removed account back.

    content and account_id are excluded from repr so a number is never
    printed in a log line or traceback. token and path are safe to show.
    """

    token: str
    path: Path
    # repr=False: file bytes must never appear in a repr or log.
    content: bytes = field(repr=False)
    stamp: Tuple[int, int]
    # repr=False: an account ID could encode a number.
    account_id: str = field(repr=False)


@dataclass(frozen=True)
class AddedAccount:
    """The result of a successful add_account call.

    number is excluded from repr so it doesn't appear in logs.
    """

    # repr=False: the stored number must not appear in a repr or log.
    number: str = field(repr=False)
    account_id: str
    note: str
    backup: Optional[Path]
    version: str


@dataclass(frozen=True)
class RemovedAccount:
    """The result of a successful remove_account call."""

    account_id: str
    backup: Optional[Path]
    version: str
    undo: Undo


# ---------------------------------------------------------------------------
# Version helpers
# ---------------------------------------------------------------------------


def version_of(path: Path, stamp: Tuple[int, int]) -> str:
    """16-character hex tag that identifies a particular on-disk version.

    Built from the first 16 hex digits of SHA-256 over the resolved path and
    both stamp fields (size and mtime_ns). Callers compare this to detect when
    the file changed between a list call and a later edit call.
    """
    text = f"{path}\n{stamp[0]}\n{stamp[1]}".encode("utf-8", "backslashreplace")
    return hashlib.sha256(text).hexdigest()[:16]


# ---------------------------------------------------------------------------
# Dictionary open helpers
# ---------------------------------------------------------------------------


def open_dictionary(settings: Settings) -> AccountDictionary:
    """Load the dictionary named in settings and return it.

    full_path resolves symlinks so the returned dictionary's .path is always
    the real file, keeping version_of consistent across calls that go through
    a symlink. Raises DictionaryError for any read problem.
    """
    return open_file(full_path(settings.dictionary))


def open_file(path: Path) -> AccountDictionary:
    """Load the dictionary at path; every read problem is a DictionaryError.

    The Settings tab uses this to check a dictionary before its path is
    saved: that it exists, has both headers and has no bad rows.
    """
    try:
        return AccountDictionary.load(path)
    except OSError as exc:
        raise DictionaryError(
            f"couldn't read {path.name}"
            f" ({exc.strerror or type(exc).__name__})"
        ) from exc


def _open_shown(settings: Settings, version: object) -> AccountDictionary:
    """Open the dictionary and confirm it still matches the caller's version.

    Raises OutOfDate when the file changed since the caller loaded it, so
    any edit is refused rather than applied to stale data.
    """
    d = open_dictionary(settings)
    if version_of(d.path, d.stamp) != version:
        raise OutOfDate(
            "the dictionary changed since it was shown here;"
            " nothing was saved. Check the list and try again"
        )
    return d


# ---------------------------------------------------------------------------
# Search
# ---------------------------------------------------------------------------


def find_entries(dictionary: AccountDictionary, search: str) -> List[Entry]:
    """Return dictionary entries that match search, newest first.

    An empty search (after strip) returns every entry. An entry matches if
    any of these holds:
      1. The search casefolded is a substring of the entry's ID casefolded.
      2. account_chars(search) uppercased is non-empty and found as a substring
         of account_chars(entry.number) uppercased.
      3. The search has no letters, digits_only(search) stripped of leading
         zeros is non-empty, and it appears in account_chars(entry.number).
         Rule 3 lets a bare number like "12345" find "000012345".
    """
    all_entries = list(reversed(dictionary.entries()))
    q = search.strip()
    if not q:
        # Empty search: return everything newest first.
        return all_entries

    q_folded = q.casefold()
    q_chars = account_chars(q).upper()
    # Strip leading zeros for digit-only searches so "12345" finds "000012345".
    q_digits = digits_only(q).lstrip("0") if not has_letters(q) else ""

    return [
        e for e in all_entries
        if (
            q_folded in e.account_id.casefold()
            or (q_chars and q_chars in account_chars(e.number).upper())
            or (not has_letters(q) and q_digits and q_digits in account_chars(e.number))
        )
    ]


# ---------------------------------------------------------------------------
# Checks of what was typed: the number, and the person's own ID
# ---------------------------------------------------------------------------


def check_number(
    typed: object,
    dictionary: AccountDictionary,
    ssns: AbstractSet[str],
) -> str:
    """Return the typed string (stripped) or raise NotAccepted with a reason.

    Performs nine checks in a fixed order. The message never quotes the
    typed text, so no number ever reaches a log or error display.
    """
    # 1. Must be a non-empty string.
    if not isinstance(typed, str):
        raise NotAccepted("type an account number")
    text = typed.strip()
    if not text:
        raise NotAccepted("type an account number")

    # 2. Length and printable-character check. Look-alike dashes and spaces
    #    (Word's non-breaking ones, often pasted along) count as plain ones.
    normed = normalize_separators(text)
    if len(text) > MAX_TYPED or not all(ch.isprintable() for ch in normed):
        raise NotAccepted("that is too long, or has characters an account number can't have")

    # 3. Format, unicode-digit, and embedded-note check.
    has_bad_alnum = any(
        ch.isalnum() and not ch.isdecimal() and not ch.isalpha()
        for ch in normed
    )
    if (
        not re.fullmatch(r"[^\W_]+(?:[- ]+[^\W_]+)*", normed)
        or has_bad_alnum
        or has_note(text)
    ):
        raise NotAccepted(
            "type only the number: letters, digits, dashes and spaces,"
            " without a note"
        )

    # 4. Too many alphanumeric characters.
    if len(account_chars(text)) > MAX_CHARS:
        raise NotAccepted("an account number can have at most 30 letters and digits")

    # 5. Too few significant digits.
    #    Leading zeros don't count in pure-digit numbers: "0000123" has only 3.
    chars = account_chars(text)
    if has_letters(text):
        sig_digits = len(digits_only(chars))
    else:
        sig_digits = len(digits_only(chars).lstrip("0") or "0")
    if sig_digits < MIN_DIGITS:
        raise NotAccepted(
            "an account number needs at least 4 digits,"
            " not counting zeros at the start"
        )

    # 6. Written in SSN format and passes the SSN validity rules.
    if _SSN_FORMAT.fullmatch(normed) and is_valid_ssn(digits_only(text)):
        raise NotAccepted("this is written like an SSN. SSNs never go into the dictionary")

    # 7. Digits match an already-approved SSN.
    if account_key(text) in {account_key(s) for s in ssns}:
        raise NotAccepted("these digits were approved as an SSN on the Scrub tab")

    # 8. Already stored in the dictionary.
    if dictionary.is_known(text):
        known = dictionary.known_id(text)
        raise NotAccepted(f"this account is already in the dictionary as {known}")

    # 9. Looks like an account ID rather than an account number.
    if dictionary.is_same_as_an_id(text):
        raise NotAccepted("this looks like an account ID, not an account number")

    return text


def check_id(typed: object, number: str, dictionary: AccountDictionary,
             ssns: AbstractSet[str]) -> Optional[str]:
    """The person's own ID for number, or None when they left it empty.

    The ID is written into every scrubbed copy, so it must not hold an account
    number or an SSN (ssns: those approved on the Scrub tab). Raises NotAccepted with a reason; the message quotes an
    ID already in the file, never the typed text.
    """
    # 1. Nothing typed: the next ACCT ID is used.
    if typed is None or typed == "":
        return None
    if not isinstance(typed, str):
        raise NotAccepted("type the account ID as text")
    text = normalize_separators(typed).strip()
    if not text:
        return None

    # 2. Length and format.
    if len(text) > MAX_ID or not _OWN_ID.fullmatch(text):
        raise NotAccepted(
            "an account ID starts with a letter and has only letters, digits,"
            f" dashes and underscores between them, at most {MAX_ID} in all"
        )

    # 3. ACCT and a number, however written: only the program gives those out,
    #    so the ID of a removed account can't come back.
    if looks_like_new_id(account_chars(text)):
        raise NotAccepted(
            "IDs with ACCT and a number are given automatically:"
            " leave the ID empty, or type a different one"
        )

    # 4. An SSN or account number in the ID would end up in every copy.
    if len(digits_only(text)) > MAX_ID_DIGITS:
        raise NotAccepted(f"an account ID can have at most {MAX_ID_DIGITS} digits")
    chars, key = account_chars(text).upper(), account_key(number)
    if key in (chars if has_letters(key) else digits_only(text)) or dictionary.holds_a_number(text):
        raise NotAccepted(
            "this ID contains an account number, which would then be readable"
            " in the scrubbed copies"
        )

    if any(account_key(ssn) in digits_only(text) for ssn in ssns):
        raise NotAccepted("this ID contains the digits of an SSN you approved")

    # 5. Taken by another account.
    known = dictionary.same_id(text)
    if known is not None:
        raise NotAccepted(f"another account already has the ID {known}")
    return text


# ---------------------------------------------------------------------------
# Note generator
# ---------------------------------------------------------------------------


def _note(number: str, settings: Settings) -> str:
    """A short warning to show next to a newly added account, or "" if none.

    Two cases produce a note:
      1. The number has exactly 9 decimal digits and passes the SSN validity
         test: warn the user to remove it if it really is an SSN.
      2. The number is shorter than the min_digits setting: warn that it is
         only replaced in context (next to a keyword or under a heading).
    number is already account_chars(typed).
    """
    # Case 1: nine decimal digits that pass the SSN validity check.
    if len(number) == 9 and number.isdecimal() and is_valid_ssn(number):
        return (
            "It has 9 digits, like an SSN."
            " If it is one, remove it: SSNs don't belong in the dictionary."
        )
    # Case 2: too short to be replaced without keyword or heading context.
    if len(account_chars(number)) < settings.min_digits:
        return (
            "It is short, so it is only replaced next to a word"
            ' like "account" or under an account heading.'
        )
    return ""


# ---------------------------------------------------------------------------
# Write operations
# ---------------------------------------------------------------------------


def add_account(
    settings: Settings,
    version: object,
    typed: object,
    ssns: AbstractSet[str],
    backup: bool,
    own_id: object = None,
) -> AddedAccount:
    """Add a new account number to the dictionary and return a result.

    own_id is the ID the person typed; empty or None gives the next ACCT ID.
    Raises NotAccepted if the number or ID is invalid, OutOfDate if the file
    changed since version was computed, and DictionaryError for file I/O
    problems.
    """
    d = _open_shown(settings, version)
    text = check_number(typed, d, ssns)
    # Give it their ID or the next one; account_chars strips separators for storage.
    account_id, _ = d.id_for(text, check_id(own_id, text, d, ssns))
    number = account_chars(text)
    note = _note(number, settings)
    try:
        bak = d.save(backup)
    except OSError as exc:
        raise DictionaryError(
            f"couldn't save {d.path.name}"
            f" ({exc.strerror or type(exc).__name__}); nothing was saved"
        ) from exc
    return AddedAccount(
        number=number,
        account_id=account_id,
        note=note,
        backup=bak,
        version=version_of(d.path, d.stamp),
    )


def remove_account(
    settings: Settings,
    version: object,
    row: object,
    backup: bool,
) -> RemovedAccount:
    """Remove an account row from the dictionary and return a result with an undo token.

    Raises NotAccepted for a bad row argument, OutOfDate when the version is
    stale, and DictionaryError for file I/O problems.
    """
    # bool is a subclass of int in Python; True would silently be treated as
    # row 1, so we reject it explicitly with an exact type check.
    if type(row) is not int:
        raise NotAccepted("bad choice")

    d = _open_shown(settings, version)

    # Read the bytes AFTER the load and version check; remove() verifies that
    # _file_stamp(path) still equals d.stamp, so these bytes belong to the
    # exact version the caller saw.
    try:
        content = d.path.read_bytes()
    except OSError as exc:
        raise DictionaryError(
            f"couldn't save {d.path.name}"
            f" ({exc.strerror or type(exc).__name__}); nothing was saved"
        ) from exc

    try:
        entry, bak = d.remove(row, backup)
    except KeyError:
        raise NotAccepted("bad choice")
    except OSError as exc:
        raise DictionaryError(
            f"couldn't save {d.path.name}"
            f" ({exc.strerror or type(exc).__name__}); nothing was saved"
        ) from exc

    # d.stamp is updated by remove() to reflect the new on-disk file.
    undo = Undo(
        token=secrets.token_hex(8),
        path=d.path,
        content=content,
        stamp=d.stamp,
        account_id=entry.account_id,
    )
    return RemovedAccount(
        account_id=entry.account_id,
        backup=bak,
        version=version_of(d.path, d.stamp),
        undo=undo,
    )


def undo_removal(undo: Undo, settings: Settings) -> str:
    """Put a removed account back and return the new version string.

    Raises OutOfDate when the settings now name a different dictionary or
    the file changed since the remove. DictionaryError for file I/O problems.
    """
    # Both sides use full_path so a symlink change is detected too.
    if full_path(settings.dictionary) != undo.path:
        raise OutOfDate(
            "the settings name another dictionary now,"
            " so this can't be undone here"
        )
    try:
        new_stamp = restore(undo.path, undo.content, undo.stamp)
    except OSError as exc:
        raise DictionaryError(
            f"couldn't save {undo.path.name}"
            f" ({exc.strerror or type(exc).__name__}); nothing was saved"
        ) from exc
    return version_of(undo.path, new_stamp)
