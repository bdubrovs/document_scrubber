"""
Collects and groups suspected account numbers across a whole run.

WHERE IT SITS
    run.py calls collect_suspects() after all files have been scrubbed, passing
    each file's list of Sighting objects (produced by TextScrubber._collect).
    The resulting List[Suspect] is stored in RunResult and passed to report.py
    (screen, CSV and the Excel list) and ui.py (the page's JSON).

DATA FLOW
    Sighting(original, location, reason) per piece of text, one per place seen
      -> collect_suspects merges by account_key: one Suspect per distinct number
      -> Suspect carries the best reason seen, the longest form, and up to
         MAX_PLACES (file, location) pairs from every file of the run
      -> sorted by group (likely first, possible_ssn next, unsure last),
         then within unsure by reason rank; likely entries stay in first-seen order

KEY RULES
    * No full number outside the Excel list file: Sighting.original holds the
      original text; callers mask it with mask_account before showing it.
    * Suspect.ssn holds a 9-digit value the person can confirm as an SSN.  It
      is a full number and must NEVER reach a CSV report, the Excel list,
      printed output or a dataclass repr. field(repr=False) keeps it out of
      repr; report.py and save_suspects_list must never read it.
    * "Best" reason = earliest in REASONS (contains is best; unlabelled ones are worst).
    * No ID is suggested for a number that shouldn't simply be added to the
      dictionary (NO_ID_REASONS).
    * collect_suspects never cuts the list. Where report.py or ui.py shows
      only part of it, a line or a total says how many more there are.
    * collect_suspects imports only from scrubber.detectors to avoid circular
      imports with scrub or report.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, FrozenSet, Iterable, List, Optional, Sequence, Tuple

from scrubber.detectors import account_chars, account_key, has_letters, ssn_to_confirm

# Reason codes, ordered best-to-worst within each group.
REASONS: Tuple[str, ...] = (
    "contains", "column", "label", "list", "after_letters", "look_alike", "unclear",  # likely accounts
    "ssn_elsewhere", "ssn_inside", "ssn_label", "nine_digits",  # possible SSN
    "beside", "too_long", "unlabelled", "unlabelled_letters",  # unsure
)

# The three groups, in display order.
GROUPS: Tuple[str, ...] = ("likely", "possible_ssn", "unsure")

# How many (file, location) pairs are stored per Suspect. Additional sightings
# still increment count so the caller can show "... and N more places".
MAX_PLACES: int = 20

# Reasons that say the number may be only a part of the real one: letters
# before it, a known account inside it, or an unclear start or end.
MAYBE_A_PART: FrozenSet[str] = frozenset({"contains", "after_letters", "unclear", "unlabelled_letters"})

# Human-readable note for each reason, shown in the suspect list.
REASON_TEXT: Dict[str, str] = {
    "contains":    "contains an account number from your dictionary",
    "column":      "under an account heading",
    "label":       "after an account word",
    "list":        "in a list of account numbers",
    "after_letters": "the letters before it may be part of the number",
    "look_alike":  "under an account heading, but looks like a phone or ZIP",
    "unclear":     "labelled as an account, but it is not clear where the number starts or ends",
    "ssn_elsewhere": "the same digits were replaced as an SSN elsewhere in this run",
    "ssn_inside":  "looks like an SSN inside a longer number",
    "ssn_label":   "labelled as an SSN, but not written like one",
    "nine_digits": "9 digits with no label",
    "beside":      "right after another number",
    "too_long":    "labelled as an account, but longer than one usually is",
    "unlabelled":  "long number with no label",
    "unlabelled_letters": "no label, and the letters before it may be part of the number",
}

# Map each reason to its group.
_REASON_GROUP: Dict[str, str] = {
    "contains":    "likely",
    "column":      "likely",
    "label":       "likely",
    "list":        "likely",
    "after_letters": "likely",
    "look_alike":  "likely",
    "unclear":     "likely",
    "ssn_elsewhere": "possible_ssn",
    "ssn_inside":  "possible_ssn",
    "ssn_label":   "possible_ssn",
    "nine_digits": "possible_ssn",
    "beside":      "unsure",
    "too_long":    "unsure",
    "unlabelled":  "unsure",
    "unlabelled_letters": "unsure",
}

# Reasons that say the number may not be an account by itself.
NO_ID_REASONS: Tuple[str, ...] = (
    "contains", "after_letters", "unclear", "ssn_elsewhere", "ssn_inside", "ssn_label",
    "nine_digits", "unlabelled_letters")

# Possible SSNs that are more than a guess, so the run ends with exit code 3.
SURE_SSN_REASONS: Tuple[str, ...] = ("ssn_elsewhere", "ssn_inside", "ssn_label")


@dataclass(frozen=True)
class Sighting:
    """One place where a suspected number was seen.

    original   the number exactly as it appears in the text (may have
               leading zeros or dashes; not yet masked)
    location   where in the file (e.g. "row 2, column A (Ref)")
    reason     why it was flagged (one of REASONS)
    """

    original: str
    location: str
    reason: str


@dataclass
class Suspect:
    """One suspected number, merged from every sighting across the whole run.

    key          the account_key() form used to match variants
    number       the longest account_chars() form seen (keeps leading zeros)
    reason       the best (earliest in REASONS) reason from all sightings
    places       up to MAX_PLACES (file, location) pairs, in sighting order
    count        total number of sightings (may exceed len(places))
    suggested_id the ID it would get, for the Excel list; set by run.py, empty
                 for the reasons in NO_ID_REASONS.  Always a str, never None.
    ssn          9-digit string to replace if approved as an SSN, or "".
                 Set by collect_suspects from the sightings; cleared by run.py
                 when the number is already a dictionary account.
                 NEVER shown or logged: field(repr=False) keeps it out of repr,
                 and report.py never reads this field.
    """

    key: str
    number: str
    reason: str
    places: List[Tuple[str, str]] = field(default_factory=list)
    count: int = 0
    suggested_id: str = ""
    ssn: str = field(default="", repr=False)

    @property
    def group(self) -> str:
        """Which display group this suspect belongs to (likely / possible_ssn / unsure)."""
        return _REASON_GROUP.get(self.reason, "unsure")

    @property
    def can_be_account(self) -> bool:
        """True when this suspect can be added to the dictionary as an account.

        A number with a suggested ID can always be added.  A nine_digits number
        can too: it may be an account number, not an SSN, and the person is best
        placed to decide.  Every other reason either means the number can't be
        added alone (contains, ssn_inside) or that it shouldn't be (ssn_label
        while invalid, unlabelled_letters …).
        """
        return bool(self.suggested_id) or self.reason == "nine_digits"


def better_reason(a: str, b: str) -> str:
    """Return whichever reason comes earlier in REASONS (earlier = better).

    Both strings must be valid reason codes. If either is not recognised, the
    other wins; if neither is, return the first argument unchanged.
    """
    try:
        rank_a = REASONS.index(a)
    except ValueError:
        return b
    try:
        rank_b = REASONS.index(b)
    except ValueError:
        return a
    return a if rank_a <= rank_b else b


def collect_suspects(
    files: Iterable[Tuple[str, Iterable[Sighting]]], ssns: Iterable[str] = (),
) -> List[Suspect]:
    """Merge all sightings into one Suspect per distinct account number.

    files   iterable of (file_name, iterable_of_Sighting); each pair is
            one file's contribution (name sightings plus content sightings)
    ssns    every SSN the run replaced, as written

    Rules:
    * One entry per account_key (matches variants with different leading zeros,
      dashes or capitalisation).
    * Keeps the best (earliest-in-REASONS) reason from all sightings. But a
      number with the digits of one of the ssns is a possible SSN, whatever
      label it has: only the whole run shows that ("SSN 212345678" in one file,
      "Account 212345678" in another).
    * number is the longest account_chars form seen; ties go to the first seen.
    * places collects up to MAX_PLACES (file, location) pairs in insertion order;
      count tallies every sighting regardless.
    * Sorted: likely first, possible_ssn next, unsure last.  Within unsure, by
      reason rank (beside before unlabelled). Within likely, stable (first-seen)
      order is kept.
    """
    suspects: Dict[str, Suspect] = {}  # key -> Suspect
    order: List[str] = []             # keys in first-seen order

    for file_name, sightings in files:
        for sighting in sightings:
            key = account_key(sighting.original)
            chars = account_chars(sighting.original)
            if key not in suspects:
                suspects[key] = Suspect(key=key, number=chars, reason=sighting.reason)
                order.append(key)
            s = suspects[key]
            # Longest account_chars form wins (first seen wins a tie).
            if len(chars) > len(s.number):
                s.number = chars
            # Best reason wins.
            s.reason = better_reason(s.reason, sighting.reason)
            # Count every sighting; store up to MAX_PLACES places.
            s.count += 1
            if len(s.places) < MAX_PLACES:
                s.places.append((file_name, sighting.location))
            # First sighting that yields an SSN value wins; later ones don't
            # override it, so a "label" sighting can't erase an earlier hit.
            if not s.ssn:
                s.ssn = ssn_to_confirm(sighting.original,
                                       sighting.reason in SURE_SSN_REASONS)

    for key in {account_key(ssn) for ssn in ssns} & suspects.keys():
        s = suspects[key]
        s.reason = "ssn_elsewhere"
        # ssn_elsewhere is a SURE_SSN_REASONS code, so try again with the
        # longest form seen and labelled=True if the loop didn't find one.
        if not s.ssn:
            s.ssn = ssn_to_confirm(s.number, True)

    # A person may know that a number is an SSN although nothing says so: any
    # plain one of 7 to 9 digits can be made one on the page (7 or 8: a cell
    # dropped its leading zeros). It is only offered; no reason changes. Not
    # when it may be just a part of something longer.
    for s in suspects.values():
        if not s.ssn and s.reason not in MAYBE_A_PART and not has_letters(s.number):
            s.ssn = ssn_to_confirm(s.number, True)

    # Sort: by group index first, then by reason rank within unsure only.
    # Likely ones preserve first-seen (reading) order.
    def sort_key(key: str) -> Tuple[int, int]:
        s = suspects[key]
        group_idx = GROUPS.index(s.group) if s.group in GROUPS else len(GROUPS)
        reason_rank = REASONS.index(s.reason) if s.reason in REASONS else len(REASONS)
        # For likely and possible_ssn, use original insertion order (stable
        # sort preserves it when rank is 0); for unsure, sort by reason rank.
        if s.group == "unsure":
            return (group_idx, reason_rank)
        return (group_idx, 0)

    order.sort(key=sort_key)
    return [suspects[k] for k in order]


def in_group(suspects: Sequence[Suspect], group: str) -> List[Suspect]:
    """Return suspects that belong to the given group."""
    return [s for s in suspects if s.group == group]


# How the name of every Excel list of suspected accounts ends.
SUSPECTS_SUFFIX: str = ".suspected.xlsx"


def suspects_path(dictionary: Path) -> Path:
    """Path of the Excel list of suspected accounts, next to the dictionary.

    Example: data/accounts.xlsx -> data/accounts.suspected.xlsx. The list is
    always a plain .xlsx, also when the dictionary is an .xlsm: Excel refuses
    to open a workbook without macros under that name.
    """
    return dictionary.with_name(dictionary.stem + SUSPECTS_SUFFIX)
