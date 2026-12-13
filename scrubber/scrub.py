"""
Turns a piece of text into its scrubbed version and records each change.

WHERE IT SITS
    Every file handler (handlers/*.py) pulls text out of its document and
    calls TextScrubber.scrub() on it, then writes the returned text back.
    This is the only place that decides what replaces what.

DATA FLOW
    text, location, optional column header
      -> detectors.py finds SSNs and account numbers
      -> each finding gets its replacement:
           SSN                 -> settings.ssn_replacement (XXX-XX-XXXX)
           account, dictionary -> its dictionary ID (ACC001), new IDs added
           account, last3      -> every digit but the last 3 masked (****789)
      -> the text is rebuilt from the end backwards (so earlier positions
         stay valid), and a Replacement record is returned for each change

KEY RULES
    * Priority when two rules want the same digits: a formatted SSN first,
      then a number already in the dictionary, then a plain keyword-marked
      SSN, then a new account number.
    * Replacements never contain an original number, so scrubbing an
      already-scrubbed text changes nothing.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import List, Optional, Tuple

from scrubber.detectors import (
    Finding,
    contains_keyword,
    digits_only,
    find_accounts,
    find_bare_ssns,
    find_formatted_ssns,
    normalize_separators,
)
from scrubber.dictionary import AccountDictionary
from scrubber.settings import Settings


@dataclass(frozen=True)
class Replacement:
    """One change made to a document, for the report.

    kind         "ssn" or "account"
    original     the original text (the report masks it before printing)
    replacement  what it was replaced with
    location     where in the file (for example "Sheet1!B4" or "page 2")
    new_id       True when a new dictionary ID was made for this account
    """

    kind: str
    original: str
    replacement: str
    location: str
    new_id: bool = False


def mask_account(raw: str) -> str:
    """Hide every digit except the last 3; keep dashes and spaces.

    "000012345" -> "******345", "0000-12345" -> "****-**345".
    Numbers with 3 or fewer digits are fully masked.
    """
    total = sum(1 for ch in raw if ch.isdecimal())
    keep_from = total - 3 if total > 3 else total
    out, seen = [], 0
    for ch in raw:
        if ch.isdecimal():
            out.append(ch if seen >= keep_from else "*")
            seen += 1
        else:
            out.append(ch)
    return "".join(out)


def mask_ssn(raw: str) -> str:
    """Show only the last 4 digits of an SSN: "***-**-6789"."""
    return "***-**-" + digits_only(raw)[-4:]


class TextScrubber:
    """Scrubs text using one run's settings and (optionally) dictionary.

    settings    the run's Settings
    dictionary  the loaded AccountDictionary; must be given in "dictionary"
                mode and is ignored in "last3" mode
    """

    def __init__(self, settings: Settings, dictionary: Optional[AccountDictionary] = None):
        if settings.mode == "dictionary" and dictionary is None:
            raise ValueError("dictionary mode needs a loaded AccountDictionary")
        self.settings = settings
        self.dictionary = dictionary if settings.mode == "dictionary" else None

    def _is_known(self, digits: str) -> bool:
        return self.dictionary is not None and self.dictionary.is_known(digits)

    def find(self, text: str, column_header: str = "") -> List[Finding]:
        """Return every finding in text, in order, with no overlaps.

        column_header  the header of the spreadsheet/table column the text
                       sits in ("" if none). A header naming an SSN or an
                       account marks plain numbers in the cell as one.
        """
        s = self.settings
        original = text
        # Detect on a copy with look-alike dashes/spaces made plain. It has the
        # same length, so every position also fits the original text.
        text = normalize_separators(text)
        column_is_ssn = bool(column_header) and contains_keyword(column_header, s.ssn_keywords)
        column_is_account = (bool(column_header)
                             and contains_keyword(column_header, s.account_keywords)
                             and not contains_keyword(column_header, s.exclude_keywords))

        # 1. Formatted SSNs win over everything.
        formatted = find_formatted_ssns(text)
        # 2. Account numbers (known ones anywhere; new ones by context).
        accounts = find_accounts(
            text, keywords=s.account_keywords, exclude=s.exclude_keywords,
            min_digits=s.min_digits, max_digits=s.max_digits,
            is_known=self._is_known, column_is_account=column_is_account,
            skip=formatted)
        known = [a for a in accounts if a.known]
        # 3. Plain SSNs, unless the dictionary already claimed those digits.
        bare = [f for f in find_bare_ssns(text, s.ssn_keywords, column_is_ssn)
                if not _overlaps_any(f, known)]
        # 4. New account numbers, unless they turned out to be plain SSNs.
        new_accounts = [a for a in accounts if not a.known and not _overlaps_any(a, bare)]

        findings = formatted + known + bare + new_accounts
        findings.sort(key=lambda f: f.start)
        # Report the characters exactly as they appear in the original.
        return [replace(f, text=original[f.start:f.end]) for f in findings]

    def replacement_for(self, finding: Finding) -> Tuple[str, bool]:
        """Return (replacement text, made a new ID?) for one finding."""
        if finding.kind == "ssn":
            return self.settings.ssn_replacement, False
        if self.dictionary is None:  # last3 mode
            return mask_account(finding.text), False
        return self.dictionary.id_for(finding.text)

    def plan(self, text: str, location: str, column_header: str = "") -> List[Tuple[int, int, str, Replacement]]:
        """Decide every replacement in text without changing it.

        Returns (start, end, new_text, Replacement) per finding, in reading
        order. Handlers whose text is split into pieces (Word runs, PDF
        characters) use this to place each replacement themselves; everyone
        else uses scrub().
        """
        if not text:
            return []
        planned = []
        # Reading order, so new IDs are numbered in the order a person
        # reading the document would meet them.
        for finding in self.find(text, column_header):
            new_text, is_new = self.replacement_for(finding)
            record = Replacement(finding.kind, finding.text, new_text, location, is_new)
            planned.append((finding.start, finding.end, new_text, record))
        return planned

    def scrub(self, text: str, location: str, column_header: str = "") -> Tuple[str, List[Replacement]]:
        """Return (scrubbed text, list of Replacements made).

        location is copied into each Replacement for the report. Text with
        nothing sensitive comes back unchanged with an empty list.
        """
        planned = self.plan(text, location, column_header)
        if not planned:
            return text, []
        # Splice from the end so earlier start/end positions stay correct.
        result = text
        for start, end, new_text, _ in reversed(planned):
            result = result[:start] + new_text + result[end:]
        return result, [record for *_, record in planned]


def _overlaps_any(finding: Finding, others: List[Finding]) -> bool:
    """True if finding shares any character position with one of others."""
    return any(finding.start < o.end and o.start < finding.end for o in others)
