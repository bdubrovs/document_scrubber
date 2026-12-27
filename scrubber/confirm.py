"""
Turns what a person approved or denied on the page into numbers, and adds
approved accounts to the dictionary.

WHERE IT SITS
    Called only by ui.py, for POST /api/confirm. A scrub by itself never gets
    here: only this module and manage.py (the Dictionary tab) save the
    dictionary.

DATA FLOW
    positions in the latest list, as the page sent them
      -> read_choice()   checks them; gives the full numbers they stand for
      -> add_accounts()  gives each approved account the ID the person typed
                         (checked by manage.check_id) or the next ACCT ID,
                         and saves the dictionary once
    copies of the run before, copies of the new run
      -> old_copies()    the earlier copies the new run didn't replace

KEY RULES
    * Nothing is added that a person didn't approve, and only numbers the
      page could offer (Suspect.can_be_account, Suspect.ssn) are accepted.
    * SSNs and denied numbers are never written to disk.
    * Choice and Added hold full numbers. They stay in memory, are kept out of
      repr, and error messages show at most the last 3 digits.
    * The dictionary may be a link: the file it points to is updated and the
      link stays.
    * Repeating a request is harmless: an account that is already there keeps
      its ID and no row is added.
    * All or nothing: one ID that can't be used, and no account is added.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import AbstractSet, FrozenSet, Iterable, List, Optional, Sequence, Tuple

from scrubber.detectors import account_key
from scrubber.dictionary import AccountDictionary, DictionaryError
from scrubber.manage import NotAccepted, check_id
from scrubber.settings import Settings, full_path
from scrubber.suspects import Suspect

# Most positions accepted in one list.
MAX_PICKS = 10_000


@dataclass(frozen=True)
class Choice:
    """A checked request.

    accounts  full numbers to add, in the order sent
    ssns      SSNs to replace, 9 digits each
    denied    Suspect.key of every number denied now
    own_ids   the ID typed for each of accounts, in the same order; "" for none
    """

    accounts: List[str] = field(repr=False)
    ssns: FrozenSet[str] = field(repr=False)
    denied: FrozenSet[str] = field(repr=False)
    own_ids: List[str] = field(default_factory=list, repr=False)


@dataclass(frozen=True)
class Added:
    """What add_accounts() did.

    ids     (full number, ID) for every approved account
    backup  the copy made of the dictionary before saving, if any
    """

    ids: List[Tuple[str, str]] = field(repr=False)
    backup: Optional[Path]


def read_choice(suspects: Sequence[Suspect], accounts: object, ssns: object,
                denied: object, own_ids: object = None) -> Choice:
    """Check the positions the page sent; return the numbers they stand for.

    suspects                the latest run's list; positions are indexes in it
    accounts, ssns, denied  straight from the request, so they can be anything
    own_ids                 also from the request: one text for each of
                            accounts, or None when no ID was typed. What an ID
                            may be is checked in add_accounts()

    Raises ValueError with a message for the page.
    """
    picked = set()
    for positions in (accounts, ssns, denied):
        if not isinstance(positions, list) or len(positions) > MAX_PICKS:
            raise ValueError("bad choice")
        for position in positions:
            # type() and not isinstance(): True is an int too. One number
            # gets one decision, so no position may come twice.
            if (type(position) is not int or not 0 <= position < len(suspects)
                    or position in picked):
                raise ValueError("bad choice")
            picked.add(position)
    if not (all(suspects[p].can_be_account for p in accounts)
            and all(suspects[p].ssn for p in ssns)):
        raise ValueError("bad choice")
    if own_ids is None:
        own_ids = [""] * len(accounts)
    if (not isinstance(own_ids, list) or len(own_ids) != len(accounts)
            or not all(isinstance(own_id, str) for own_id in own_ids)):
        raise ValueError("bad choice")
    if not accounts and not ssns:
        raise ValueError("approve at least one number")

    # An SSN is replaced wherever its digits stand, so the same digits can't
    # also be an account or stay readable. account_key: one of the two may
    # have lost its leading zeros.
    chosen = frozenset(suspects[p].ssn for p in ssns)
    ssn_keys = {account_key(ssn) for ssn in chosen}
    if any(suspects[p].key in ssn_keys for p in accounts):
        raise ValueError("the same digits are approved as an account and as an SSN; "
                         "undo one of them")
    for position in denied:
        suspect = suspects[position]
        if suspect.ssn in chosen or suspect.key in ssn_keys:
            raise ValueError(f"the number ending {suspect.key[-3:]} that you denied has the same "
                             f"digits as an SSN you approved; undo one of them")
    return Choice([suspects[p].number for p in accounts], chosen,
                  frozenset(suspects[p].key for p in denied), list(own_ids))


def add_accounts(numbers: Sequence[str], settings: Settings,
                 own_ids: Sequence[str] = (), ssns: AbstractSet[str] = frozenset()) -> Added:
    """Add these accounts to the dictionary and save it once.

    own_ids holds the ID typed for each number, "" for the next ACCT ID; empty
    when none was typed. ssns are the approved SSNs, which no ID may contain.
    An account that is already there keeps the ID it has.
    Raises DictionaryError if the dictionary can't be read or saved, and
    NotAccepted if an ID can't be used, each with a message for the page;
    nothing was added then.
    """
    path = full_path(settings.dictionary)
    try:
        dictionary = AccountDictionary.load(path)
        ids = _give_ids(dictionary, numbers, own_ids or [""] * len(numbers), ssns)
        return Added(ids, dictionary.save(settings.backup_dictionary))
    except OSError as exc:
        raise DictionaryError(f"couldn't save {path.name} ({exc.strerror or type(exc).__name__}); "
                              f"nothing was added to it") from exc


def _give_ids(dictionary: AccountDictionary, numbers: Sequence[str],
              own_ids: Sequence[str], ssns: AbstractSet[str]) -> List[Tuple[str, str]]:
    """Give every number its ID, in memory only. Returns (number, ID) pairs.

    Raises NotAccepted, naming the number by its last 3 characters, when a
    typed ID can't be used.
    """
    ids, typed = [], []
    for number, own_id in zip(numbers, own_ids):
        checked = None
        # A repeated request: the account was saved with its ID before.
        if not dictionary.is_known(number):
            try:
                checked = check_id(own_id, number, dictionary, ssns)
            except NotAccepted as exc:
                raise _refused_id(number, str(exc)) from None
        if checked:
            typed.append((number, checked))
        ids.append((number, dictionary.id_for(number, checked)[0]))
    # check_id knew only the accounts before its own in the list. Now that all
    # are there, look for the number of a later one inside an ID.
    for number, own_id in typed:
        if dictionary.holds_a_number(own_id):
            raise _refused_id(number, "this ID contains the number of another account you approved")
    return ids


def _refused_id(number: str, reason: str) -> NotAccepted:
    """The error for an ID that can't be used; the number shows 3 characters."""
    return NotAccepted(f"the ID for the number ending {number[-3:]}: {reason}. Nothing was added")


def old_copies(before: Iterable[Optional[Path]], after: Iterable[Optional[Path]]) -> List[Path]:
    """The copies of the run before that still exist and weren't replaced.

    A copy named after an approved number gets another name the next time
    ("stmt ACCT4.csv"), and a file that fails the second time gets no new
    copy. Either way the earlier copy still shows the number.
    None stands for a file without a copy.
    """
    current = {_same_file_key(path) for path in after if path and path.exists()}
    return [path for path in before
            if path and path.exists() and _same_file_key(path) not in current]


def _same_file_key(path: Path) -> Tuple[int, int]:
    """Equal for two paths to one file, also when only their capitals differ."""
    info = path.stat()
    return info.st_dev, info.st_ino
