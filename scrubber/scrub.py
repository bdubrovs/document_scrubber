"""
Turns a piece of text into its scrubbed version and records each change.

WHERE IT SITS
    Every file handler (handlers/*.py) pulls text out of its document and
    calls TextScrubber.scrub() on it, then writes the returned text back.
    This is the only place that decides what replaces what.

DATA FLOW
    text, location, optional column header (or, for a PDF page, the table
    cells found under a heading: ColumnCell)
      -> detectors.py finds SSNs and account numbers
      -> each finding gets its replacement:
           SSN                    -> settings.ssn_replacement (XXX-XX-XXXX)
           account in the
           dictionary, dictionary -> its dictionary ID (ACCT1)
           mode; last3 mode       -> every digit or letter but the last 3
                                     masked (****789, *******567)
           any other account      -> none: it is left as it is and listed as
                                     suspected, with the reason. So is a longer
                                     number holding a dictionary account
      -> the text is rebuilt from the end backwards (so earlier positions
         stay valid), and a Replacement record is returned for each change

KEY RULES
    * Only accounts in the dictionary are replaced, in both modes. A number that
      only looks like an account never is, and is never added to the dictionary:
      a wrong guess would be repeated in every later file.
    * find() still returns such numbers: tables.py needs them to tell a number
      from a column label.
    * Priority when two rules want the same digits: a confirmed SSN first,
      then a formatted SSN, then a number already in the dictionary, then a
      plain keyword-marked SSN, then a longer number holding a dictionary
      account, then a suspected account number.
    * A PDF page is read as one text, and its table cells are then looked at
      once more on their own, with the heading printed above them. A cell can
      add a finding or say what kind it is, but never undoes a known account.
    * Replacements never contain an original number, so scrubbing an
      already-scrubbed text changes nothing. Nor is any part of one of our IDs
      suspected, in whatever style it was typed into the dictionary.
    * While scrubbing, suspected account numbers that were NOT replaced are
      collected as Sightings, each with the reason it is suspected. The caller
      starts a fresh list per file (start_suspects) and takes it when the file
      is done (take_suspects). Nothing is cut from it here.
    * settings.review_numbers = no only leaves out long numbers with no label.
      Likely accounts and possible SSNs are always collected.
"""

from __future__ import annotations

import bisect
import re
from contextlib import contextmanager
from dataclasses import dataclass, replace
from typing import AbstractSet, Dict, FrozenSet, Iterator, List, Sequence, Set, Tuple

from scrubber.detectors import (
    ACCOUNT_KEYWORD_WINDOW,
    NUMBER_WORDS,
    SSN_KEYWORD_WINDOW,
    Finding,
    SpanLookup,
    account_chars,
    account_key,
    blank_out,
    contains_keyword,
    digits_only,
    find_accounts,
    find_bare_ssns,
    find_beside_lettered,
    find_confirmed_ssns,
    find_formatted_ssns,
    find_inside,
    find_labelled_rest,
    find_lettered_accounts,
    find_review_numbers,
    find_ssn_column_rest,
    find_ssn_inside,
    is_account_number_header,
    is_bare_heading,
    is_empty_value,
    is_new_lettered,
    is_phone_or_zip,
    keyword_before,
    names_ssn_column,
    reading_form,
)
from scrubber.dictionary import AccountDictionary
from scrubber.settings import Settings
from scrubber.suspects import Sighting, better_reason


@dataclass(frozen=True)
class Replacement:
    """One change made to a document, for the report.

    kind         "ssn" or "account"
    original     the original text (the report masks it before printing)
    replacement  what it was replaced with
    location     where in the file (for example "Sheet1!B4" or "page 2")
    """

    kind: str
    original: str
    replacement: str
    location: str


@dataclass(frozen=True)
class ColumnCell:
    """One table cell on a PDF page that has a heading above it.

    start, end  where the cell's text is in the page text
    header      the heading ("Account Number"), judged like the header of a
                spreadsheet column
    """

    start: int
    end: int
    header: str


def mask_account(raw: str) -> str:
    """Hide every digit and letter except the last 3; keep dashes and spaces.

    "000012345" -> "******345", "0000-12345" -> "****-**345",
    "AB-1234567" -> "**-****567". Values with 3 or fewer are fully masked.
    """
    total = sum(1 for ch in raw if ch.isalnum())
    keep_from = total - 3 if total > 3 else total
    out, seen = [], 0
    for ch in raw:
        if ch.isalnum():
            out.append(ch if seen >= keep_from else "*")
            seen += 1
        else:
            out.append(ch)
    return "".join(out)


# What mask_account writes, with its dashes and spaces taken out: stars, then
# the letters or digits that were kept (at most 3).
_MASKED_ACCOUNT = re.compile(r"\*+[^\W_]{1,3}")


def mask_ssn(raw: str) -> str:
    """Show only the last 4 digits of an SSN: "***-**-6789"."""
    return "***-**-" + digits_only(raw)[-4:]


class TextScrubber:
    """Scrubs text using one run's settings and dictionary.

    settings    the run's Settings
    dictionary  the loaded AccountDictionary, in both modes: it says which
                accounts to replace. It is only read, never added to.
    """

    def __init__(self, settings: Settings, dictionary: AccountDictionary,
                 confirmed_ssns: AbstractSet[str] = frozenset()):
        """Create a scrubber.

        confirmed_ssns  9-digit strings the user approved as SSNs; they are
                        replaced wherever their digits appear, in any layout,
                        before the other rules run.  Only in memory; never
                        written to the dictionary file.
        """
        if dictionary is None:
            raise ValueError("both modes need a loaded AccountDictionary")
        self.settings = settings
        self.dictionary = dictionary
        self.confirmed_ssns: FrozenSet[str] = frozenset(confirmed_ssns)
        self._kinds: Dict[str, Tuple[bool, bool]] = {}  # see _column_kinds
        self._within = ""  # put before every place, see within()
        self.start_suspects()

    # ------------------------------------------------- suspected numbers
    @contextmanager
    def within(self, label: str) -> Iterator[None]:
        """Put label before the place of every number suspected in this block.

        For a document inside another one, whose own handler knows only places
        such as "Sheet1!B4". Blocks can be nested.
        """
        outer = self._within
        self._within = outer + label
        try:
            yield
        finally:
            self._within = outer

    def start_suspects(self) -> None:
        """Start a fresh list of suspected numbers (one per file)."""
        # (location, account_key) -> Sighting: each number once per place.
        self._sightings: Dict[Tuple[str, str], Sighting] = {}
        # Longer numbers left as they are although they hold a dictionary
        # account, exactly as written: safety.py must not take them for misses.
        self.left_inside: Set[str] = set()
        # The same for longer numbers with an SSN's shape in them.
        self.left_ssns: Set[str] = set()

    def take_suspects(self) -> List[Sighting]:
        """Return the list, in the order the numbers were met, and start a fresh one."""
        sightings = list(self._sightings.values())
        self.start_suspects()
        return sightings

    def _collect(self, text: str, findings: List[Finding], listed: List[Finding],
                 location: str, column_header: str, unlabelled: bool,
                 columns: Sequence[ColumnCell] = (), written: str = "",
                 cell_starts: Sequence[int] = ()) -> None:
        """Add the suspected numbers in text that are not being replaced.

        findings    what was found in text: replaced, or in listed too
        listed      suspected numbers already found by their context
        unlabelled  also look for long numbers that have no label
        columns, cell_starts  as for plan()
        written     as for _find
        """
        s = self.settings
        normalised = reading_form(text)
        suspected = list(listed)
        # A column headed "Phone", "Amount", ... holds no account numbers.
        excluded = bool(column_header) and contains_keyword(column_header, s.exclude_keywords)
        # A longer number that looks like it holds an SSN is listed as that,
        # whatever else it was taken for (see _joined).
        replaced = _split(findings)[0]
        left = blank_out(normalised, replaced)
        longer = find_ssn_inside(left, s.ssn_keywords)
        # Under an SSN heading, every number left is one.
        headed = [(0, len(text), column_header)] + [(c.start, c.end, c.header) for c in columns]
        for start, end, header in headed:
            if self._column_kinds(header)[0]:
                cell = left[start:end]
                found = find_ssn_inside(cell, s.ssn_keywords, True)
                rest = blank_out(cell, found)
                longer += [_moved(f, start) for f in found + find_ssn_column_rest(rest)]
        longer = self._outside_ids(written or normalised, longer)
        if longer:
            suspected = _joined(suspected, longer)
        if unlabelled and not excluded:
            taken = SpanLookup(suspected)
            for f in find_review_numbers(normalised, taken=findings,
                                         exclude=s.exclude_keywords, min_digits=s.min_digits):
                if (taken.overlaps(f.start, f.end)
                        or self.dictionary.in_id(written or normalised, f.start, f.end)):
                    continue
                if (len(digits_only(f.text)) > s.max_digits
                        and self._has_label(normalised, f, column_header, columns)):
                    f = replace(f, reason="too_long")
                elif keyword_before(normalised, f.start, s.ssn_keywords, SSN_KEYWORD_WINDOW):
                    f = replace(f, reason="ssn_label")
                if s.review_numbers or f.reason not in NO_LABEL:
                    suspected.append(f)
        # The safety net: labelled numbers that nothing above took.
        def ssn_label(number: Finding) -> bool:
            """True if number follows an SSN word or is under an SSN heading."""
            glued = _WORD_AT_START.match(number.text)
            return (any(self._column_kinds(h)[0] for h in _headers(number, column_header, columns))
                    or glued is not None and glued.group(0).lower() in s.ssn_keywords
                    or keyword_before(normalised, number.start, s.ssn_keywords, SSN_KEYWORD_WINDOW,
                                      s.exclude_keywords))

        whole = self._outside_ids(written or normalised, find_labelled_rest(
            normalised,
            covered=replaced + [f for f in suspected if f.reason not in _NOT_FINAL],
            parts=[f for f in suspected if f.reason in _NOT_FINAL],
            listing=[f for f in findings + suspected if f.kind != "ssn" and f.reason not in NO_LABEL],
            ssns=[f for f in findings if f.kind == "ssn"],
            ssn_label=ssn_label,
            digits_label=lambda f: not excluded and self._has_label(normalised, f, column_header, columns),
            letters_label=lambda f: not excluded and self._has_letters_label(
                normalised, f, column_header, columns),
            is_known=self._is_known, min_digits=s.min_digits, max_digits=s.max_digits,
            breaks=[*cell_starts, *(at for c in columns for at in (c.start, c.end + 1))]))
        # A whole number stands in for the part of it that was listed.
        beside = s.with_letters in ("review", "keyword") and not excluded
        suspected = _joined(suspected, [f for f in whole if beside or f.reason != "beside"])
        # Last, because it needs to know every number replaced or listed.
        if beside:
            suspected += [f for f in find_beside_lettered(
                normalised, covered=findings + suspected, is_known=self._is_known,
                is_id=self._is_id, min_digits=s.min_digits, max_digits=s.max_digits)
                if not self.dictionary.in_id(written or normalised, f.start, f.end)]
        for item in sorted(suspected, key=lambda f: f.start):
            number = text[item.start:item.end]
            if item.reason in ("column", "label", "list") and _WITH_A_WORD.search(reading_form(number)):
                item = replace(item, reason="unclear")  # "87654321-paid": no such account
            self._add_sighting(Sighting(number, location, item.reason))
            if item.reason == "contains":
                self.left_inside.add(number)
            elif item.reason == "ssn_inside" and not find_formatted_ssns(reading_form(number)):
                # An SSN by itself stays in the check: elsewhere it must be gone.
                self.left_ssns.add(number)

    def _has_label(self, text: str, number: Finding, column_header: str,
                   columns: Sequence[ColumnCell]) -> bool:
        """True if number follows an account word or is under an account heading."""
        s = self.settings
        headers = _headers(number, column_header, columns)
        return any(self._column_kinds(header)[1] for header in headers) or keyword_before(
            text, number.start, s.account_keywords, ACCOUNT_KEYWORD_WINDOW, s.exclude_keywords)

    def _has_letters_label(self, text: str, number: Finding, column_header: str,
                           columns: Sequence[ColumnCell]) -> bool:
        """_has_label for a number with letters, as the with_letters setting allows."""
        s = self.settings
        if s.with_letters == "off":
            return False
        headers = _headers(number, column_header, columns)
        return any(is_account_number_header(header, s.account_keywords, s.exclude_keywords)
                   for header in headers) or s.with_letters != "column" and keyword_before(
            text, number.start, s.account_keywords, ACCOUNT_KEYWORD_WINDOW, s.exclude_keywords)

    def _add_sighting(self, new: Sighting) -> None:
        """Add one suspected number, or merge it into the same one in that place.

        A number can come up twice in one place: Word reads a paragraph with
        tracked changes in several views, and everything on a PDF page is in
        the place "page 1". Then the best reason is kept, so a label further
        down the page counts, and the longest form, so leading zeros survive.
        """
        new = replace(new, location=self._within + new.location)
        # 000123456 and 123456 are the same number.
        key = (new.location, account_key(new.original))
        old = self._sightings.get(key)
        if old is not None:
            longer = len(account_chars(new.original)) > len(account_chars(old.original))
            new = Sighting(new.original if longer else old.original, old.location,
                           better_reason(old.reason, new.reason))
        self._sightings[key] = new

    def _is_known(self, number: str) -> bool:
        """True for an account in the dictionary, the only ones replaced."""
        if self.settings.mode == "last3" and len(account_chars(number)) <= 3:
            # The end of one of our own masks: "******345" holds "345", which
            # is also how the entry 000000345 can be written.
            return False
        return self.dictionary.is_known(number)

    def _is_id(self, text: str) -> bool:
        """True for one of our replacement IDs (ACCT1), never an account."""
        return self.dictionary.is_id(text)

    def is_own_replacement(self, text: str) -> bool:
        """True if the WHOLE text is something this tool writes itself.

        That is the SSN replacement, one of our IDs (ACCT1) or, in last3
        mode, a masked account ("****-**345"). The PDF handler uses it to
        put such text back where it is drawn when a scrubbed page is read
        again. Text that only contains a replacement gives False.
        """
        if text == self.settings.ssn_replacement or self._is_id(text):
            return True
        # Masks are only ours in last3 mode: stars, then what was kept.
        return self.settings.mode == "last3" and _MASKED_ACCOUNT.fullmatch(
            re.sub(r"[ -]", "", text)) is not None

    def ends_in_label(self, text: str) -> bool:
        """True if a number right after text would count as labelled.

        Text such as "Account Number" or "SSN:", judged by the same rule as
        the numbers themselves (detectors.keyword_before). The PDF handler
        uses it to keep a label and the number under it together.
        """
        s = self.settings
        text = reading_form(text)
        return (keyword_before(text, len(text), s.account_keywords,
                               ACCOUNT_KEYWORD_WINDOW, s.exclude_keywords)
                or keyword_before(text, len(text), s.ssn_keywords, SSN_KEYWORD_WINDOW))

    # ----------------------------------------------- column-header questions
    def _column_kinds(self, header: str) -> Tuple[bool, bool]:
        """Return (is_ssn_column, is_account_column) for a column header.

        An empty header gives (False, False). A header containing an SSN
        keyword marks an SSN column; one containing an account keyword but
        no exclude word marks an account column. The two are independent.
        """
        if not header:
            return (False, False)
        if header in self._kinds:  # a column has one header and many cells
            return self._kinds[header]
        s = self.settings
        is_ssn = contains_keyword(header, s.ssn_keywords)
        is_account = (contains_keyword(header, s.account_keywords)
                      and not contains_keyword(header, s.exclude_keywords))
        self._kinds[header] = (is_ssn, is_account)
        return self._kinds[header]

    def names_ssn(self, header: str) -> bool:
        """True when header says the column holds SSNs and nothing else.

        The one rule, for every file type, for whether 7 or 8 digits are an SSN
        that lost its leading zeros (see detectors.names_ssn_column).
        """
        s = self.settings
        return self._column_kinds(header)[0] and names_ssn_column(
            header, s.ssn_keywords, (*s.account_keywords, *s.exclude_keywords))

    def marks_column(self, header: str) -> bool:
        """True when header names an SSN or account column.

        Used by tables.py to decide whether a column is worth looking into.
        Any header that would change how scrub() treats cell text returns True.
        """
        return any(self._column_kinds(header))

    def names_number(self, header: str) -> bool:
        """True when header says the column holds the number itself.

        Stricter than marks_column: requires an SSN keyword, or the header to
        be an account NUMBER header ("Account Number", "Acct No", "Account #").
        "From Account" marks a column but does not name a number; it may hold
        an account name or ID rather than a number, so only marks_column fires.
        """
        s = self.settings
        return (contains_keyword(header, s.ssn_keywords)
                or is_account_number_header(header, s.account_keywords,
                                            s.exclude_keywords))

    def is_bare_heading(self, text: str) -> bool:
        """True when text is nothing but an account or SSN column heading.

        Delegates to detectors.is_bare_heading with the account keywords and
        SSN keywords from settings combined. Used by tables.py to tell apart a
        bare "Account Number" or "SSN" header from a title that happens to
        mention an account ("Account Activity Report").
        """
        s = self.settings
        return is_bare_heading(text, list(s.account_keywords) + list(s.ssn_keywords))

    def is_empty_value(self, text: str) -> bool:
        """True for "n/a", "none" or "Account closed": data, not a label."""
        s = self.settings
        return is_empty_value(text, list(s.account_keywords) + list(s.ssn_keywords))

    def is_replaced(self, text: str) -> bool:
        """True if text holds something a previous scrub wrote.

        Any of these qualifies:
          * the text contains '*' (last3-mode masks);
          * the text contains settings.ssn_replacement, unless that
            replacement itself contains an SSN keyword (a replacement of
            "SSN" would otherwise disqualify every "SSN" header);
          * _is_id(text), i.e. the whole text is a dictionary ID;
          * _is_id of any ``[\\w-]+`` token inside text.

        Used by tables.py so that a scrubbed cell is never read as a column
        label, keeping header_rows() stable across runs (second-run safety).
        """
        s = self.settings
        # '*' appears in every last3 replacement ("****789").
        if "*" in text:
            return True
        # ssn_replacement appears verbatim, unless it names an SSN keyword
        # (replacement = "SSN" would wrongly disqualify an "SSN" header).
        if s.ssn_replacement and not contains_keyword(s.ssn_replacement, s.ssn_keywords):
            if s.ssn_replacement in text:
                return True
        # Whole text is an ID (ACCT4), or a token inside it is ("acct ACCT5,").
        if self._is_id(text):
            return True
        for m in re.finditer(r"[\w-]+", text):
            if self._is_id(m.group(0)):
                return True
        return False

    def find(self, text: str, column_header: str = "") -> List[Finding]:
        """Return every finding in text, in order, with no overlaps.

        column_header  the header of the spreadsheet/table column the text
                       sits in ("" if none). A header naming an SSN or an
                       account marks plain numbers in the cell as one.
        """
        return self._find(text, column_header)[0]

    def _find(self, text: str, column_header: str = "",
              cell_starts: Sequence[int] = (),
              written: str = "") -> Tuple[List[Finding], List[Finding]]:
        """find(), plus the values with letters to list for review.

        cell_starts  where table cells start in text (PDF pages only)
        written      the text as it is written, where text is another reading
                     of it, of the same length (plan_name); for finding IDs
        """
        s = self.settings
        original = text
        # Detect on a copy with look-alike dashes/spaces made plain, and dashes
        # that are punctuation set apart. It has the same length, so every position also fits the original text.
        text = reading_form(text)
        column_is_ssn, column_is_account = self._column_kinds(column_header)

        # 1. Confirmed SSNs win over everything; formatted SSNs that don't
        #    overlap them come next.
        confirmed = find_confirmed_ssns(text, self.confirmed_ssns)
        formatted = confirmed + [f for f in find_formatted_ssns(text)
                                 if not _overlaps_any(f, confirmed)]
        # 2. Account numbers (known ones anywhere; new ones by context).
        accounts = find_accounts(
            text, keywords=s.account_keywords, exclude=s.exclude_keywords,
            min_digits=s.min_digits, max_digits=s.max_digits,
            is_known=self._is_known, column_is_account=column_is_account,
            skip=formatted, cell_starts=cell_starts)
        # 2a. Digits-only numbers that follow one with letters in a list
        #     ("Accounts: AB1234567, 12345678").
        accounts = self._extend_lists(text, accounts, formatted, cell_starts)
        # 2b. Account numbers with letters (AB1234567).
        lettered, lettered_review = find_lettered_accounts(
            text, keywords=s.account_keywords, exclude=s.exclude_keywords,
            min_digits=s.min_digits, max_digits=s.max_digits,
            is_known=self._is_known, is_id=self._is_id, policy=s.with_letters,
            column_is_account_number=bool(column_header) and is_account_number_header(
                column_header, s.account_keywords, s.exclude_keywords),
            digit_accounts=accounts, cell_starts=cell_starts)
        # A dictionary entry written with a space ("AB 1234567") can cover a
        # digits-only finding ("1234567"): the whole entry wins. An SSN
        # still wins over both.
        lettered = [f for f in lettered if not _overlaps_any(f, formatted)]
        accounts = [a for a in accounts if not _overlaps_any(a, lettered)]
        accounts = sorted(accounts + lettered, key=lambda f: f.start)
        known = [a for a in accounts if a.known]
        # 3. Plain SSNs, unless the dictionary or a confirmed SSN already
        #    claimed those digits.  Without excluding confirmed, a labelled
        #    plain SSN would be replaced twice, giving XXX-XX-XXXXXX.
        bare = [f for f in find_bare_ssns(text, s.ssn_keywords, column_is_ssn,
                                             self.names_ssn(column_header))
                if not _overlaps_any(f, known + confirmed)]
        # 4. Dictionary accounts that are only part of something longer.
        inside = find_inside(blank_out(text, formatted + known + bare),
                             self._is_known, s.min_digits)
        # 5. New account numbers, unless they turned out to be one of those.
        new_accounts = [a for a in accounts if not a.known and not _overlaps_any(a, bare + inside)]

        inside, new_accounts, lettered_review = (
            self._outside_ids(written or text, found)
            for found in (inside, new_accounts, lettered_review))

        findings = formatted + known + bare + inside + new_accounts
        findings.sort(key=lambda f: f.start)
        review = [r for r in lettered_review if not _overlaps_any(r, findings)]
        # Report the characters exactly as they appear in the original.
        return ([replace(f, text=original[f.start:f.end]) for f in findings],
                [replace(f, text=original[f.start:f.end]) for f in review])

    def _outside_ids(self, text: str, found: List[Finding]) -> List[Finding]:
        """found without what is only part of one of our own IDs (CUST_170012).

        A dictionary account stays, even if another account's ID is the same
        number: it must be replaced.
        """
        return [f for f in found if f.known or not self.dictionary.in_id(text, f.start, f.end)]

    def _add_columns(self, text: str, findings: List[Finding], review: List[Finding],
                     columns: Sequence[ColumnCell]) -> Tuple[List[Finding], List[Finding]]:
        """Add what the headings above table cells say to a page's findings.

        findings  what the page text gave, in order, with no overlaps
        review    the values with letters to list for review
        columns   the cells with a heading above them; they never overlap

        Each cell is scrubbed on its own, so its value can't start a list
        that runs into the next column. Returns new (findings, review).
        """
        starts = [f.start for f in findings]
        in_cells: List[Finding] = []
        added: List[Finding] = []
        replaced = set()  # indexes of page findings a cell's finding stands in for
        review = list(review)
        for cell in columns:
            value = text[cell.start:cell.end]
            if is_phone_or_zip(reading_form(value)):
                # Could be an account written that way: a person decides.
                found, listed = [], [Finding(0, len(value), "review", value, reason="look_alike")]
            else:
                found, listed = self._find(value, cell.header)
            review.extend(_moved(r, cell.start) for r in listed)
            in_cells.extend(_moved(f, cell.start) for f in found)
        # SSNs and known accounts first: they win over a suspected number that
        # reaches outside the cell, which other values then needn't give way to.
        sure, unsure = _split(in_cells)
        for finding in sure + unsure:
            # The page findings this one touches: from the last that
            # starts at or before it, to the last that starts inside it.
            first = max(bisect.bisect_right(starts, finding.start) - 1, 0)
            last = bisect.bisect_left(starts, finding.end)
            touched = [i for i in range(first, last)
                       if i not in replaced and _overlaps_any(finding, [findings[i]])]
            # A known account stays as it is, and so does a finding that
            # reaches outside this value.
            if any(findings[i].known
                   or (findings[i].start < finding.start or findings[i].end > finding.end)
                   and (findings[i].kind == "ssn" or not (finding.known or finding.kind == "ssn"))
                   for i in touched):
                continue
            replaced.update(touched)
            added.append(finding)
        kept = [f for i, f in enumerate(findings) if i not in replaced]
        if replaced:
            # A longer number may have held a second account besides the cell's.
            plain = reading_form(text)
            added += self._outside_ids(plain, find_inside(
                blank_out(plain, kept + added), self._is_known, self.settings.min_digits))
        result = sorted(kept + added, key=lambda f: f.start)
        return result, [r for r in review if not _overlaps_any(r, result)]

    def _extend_lists(self, text: str, accounts: List[Finding],
                      formatted: List[Finding],
                      cell_starts: Sequence[int] = ()) -> List[Finding]:
        """Add the digits-only accounts reached through one with letters.

        accounts     the digits-only accounts found so far
        formatted    formatted SSNs, never matched again
        cell_starts  as for _find

        In "Accounts: AB1234567, 12345678" the keyword is too far back for
        the second number, so it counts only because it follows the first.
        That holds whatever with_letters says about the first one itself, so
        lettered values are looked up here as if it were "keyword". Repeats
        while a list switches kind again ("AB1234567, 12345678, CD7654321,
        23456789"); each round adds at least one account, so it ends.
        """
        s = self.settings
        while True:
            lettered, _ = find_lettered_accounts(
                text, keywords=s.account_keywords, exclude=s.exclude_keywords,
                min_digits=s.min_digits, max_digits=s.max_digits,
                is_known=self._is_known, is_id=self._is_id, policy="keyword",
                digit_accounts=accounts, cell_starts=cell_starts)
            if not lettered:
                return accounts
            longer = find_accounts(
                text, keywords=s.account_keywords, exclude=s.exclude_keywords,
                min_digits=s.min_digits, max_digits=s.max_digits,
                is_known=self._is_known, skip=formatted,
                lettered_ends=sorted(f.end for f in lettered), cell_starts=cell_starts)
            added = [f for f in longer if not _overlaps_any(f, accounts)]
            if not added:
                return accounts
            accounts = sorted(accounts + added, key=lambda f: f.start)

    def replacement_for(self, finding: Finding) -> str:
        """The replacement text for an SSN or an account in the dictionary."""
        if finding.kind == "ssn":
            return self.settings.ssn_replacement
        if self.settings.mode == "last3":
            return mask_account(finding.text)
        return self.dictionary.known_id(finding.text)

    def plan(self, text: str, location: str, column_header: str = "",
             columns: Sequence[ColumnCell] = (),
             cell_starts: Sequence[int] = (),
             unlabelled: bool = True) -> List[Tuple[int, int, str, Replacement]]:
        """Decide every replacement in text without changing it.

        Returns (start, end, new_text, Replacement) per finding, in reading
        order. Handlers whose text is split into pieces (Word runs, PDF
        characters) use this to place each replacement themselves; everyone
        else uses scrub().

        columns      table cells in text with a heading above them (PDF pages)
        cell_starts  sorted positions where a cell starts a new column; a
                     space there doesn't continue a list
        unlabelled   False to not collect long numbers that have no label
        """
        if not text:
            return []
        findings, listed = self._find(text, column_header, cell_starts)
        if columns:
            findings, listed = self._add_columns(text, findings, listed, columns)
        replaced, suspected = _split(findings)
        self._collect(text, findings, suspected + listed, location, column_header, unlabelled,
                      columns, cell_starts=cell_starts)
        return self._plan_replacements(replaced, location)

    def _plan_replacements(self, replaced: List[Finding],
                           location: str) -> List[Tuple[int, int, str, Replacement]]:
        """What plan() returns, for findings that are to be replaced."""
        planned = []
        for finding in replaced:
            new_text = self.replacement_for(finding)
            planned.append((finding.start, finding.end, new_text,
                            Replacement(finding.kind, finding.text, new_text, location)))
        return planned

    def plan_name(self, name: str, location: str) -> List[Tuple[int, int, str, Replacement]]:
        """plan() for a file or folder name (without its extension).

        Names often join words with "_" or "-" ("John_123-45-6789"), which
        would hide a number: it must stand alone to be found. So the name is
        read with "_", and any "-" that isn't between two digits, as spaces
        (same length, so positions match). A dash between digits is part of
        the number ("123-45-6789", "0000-12345").

        Read that way, the account AB-7654321 falls apart, and listing just
        "7654321" would invite the owner to approve a different account. So
        for the list, not for the replacements, such codes are put together
        again (see _name_codes).
        """
        spaced = _NAME_JOINERS.sub(" ", name)
        findings, listed = self._find(spaced, written=name)
        replaced, suspected = _split(findings)
        suspected += listed
        # A code around something that is replaced is no code of its own.
        codes = [span for span in self._name_codes(name)
                 if not _overlaps_any(span, replaced)
                 and not self.dictionary.in_id(name, span.start, span.end)]
        reading = spaced
        if codes:
            loose = find_review_numbers(reading_form(spaced), taken=replaced,
                                        exclude=self.settings.exclude_keywords,
                                        min_digits=self.settings.min_digits)
            for code in codes:
                reading = reading[:code.start] + code.text + reading[code.end:]
            findings, listed = self._find(reading, written=name)
            suspected = [f for f in _split(findings)[1] + listed if not _overlaps_any(f, replaced)]
            # With no label, a code in a text is not listed. In a name its
            # digits would be, as a long number, so list the whole code.
            for code in codes:
                part = next((n for n in loose if _overlaps_any(n, [code])), None)
                if part is None or _overlaps_any(code, suspected):
                    continue
                if part.reason not in NO_LABEL:
                    suspected.append(replace(code, reason=part.reason))
                elif self.settings.review_numbers:  # its letters are part of it here
                    suspected.append(replace(code, reason="unlabelled"))
        self._collect(reading, replaced + suspected, suspected, location, "", True, written=name)
        return self._plan_replacements(replaced, location)

    def _name_codes(self, name: str) -> List[Finding]:
        """The dashed codes in a name that could be account numbers with letters.

        "ab-7654321" and "12-AB-34567" are; the letters must be 3 or fewer, as
        in the dictionary (has_note), and not a word that says what the number
        is: "Statement-7654321", "Acct-7654321", "No-7654321" and
        "tel-7654321" are a word and a number.
        """
        s = self.settings
        words = (*s.account_keywords, *s.ssn_keywords, *s.exclude_keywords, *NUMBER_WORDS)

        def fits(piece: str) -> bool:
            """True for a piece that can be part of a code: digits, or a few letters."""
            return piece.isdecimal() or (piece.isalpha() and len(piece) <= 3
                                         and not contains_keyword(piece, words))

        codes = []
        for run in _DASHED_NAME_RUN.finditer(name):
            start, taken = run.start(), []  # the code being built
            for piece in [*run.group(0).split("-"), ""]:  # "" ends the last code
                if piece and fits(piece):
                    taken.append(piece)
                    continue
                code = "-".join(taken)
                if len(taken) > 1 and is_new_lettered(code, self._is_known, self._is_id,
                                                      s.min_digits, s.max_digits):
                    codes.append(Finding(start, start + len(code), "review", code))
                start += len(code) + bool(taken) + len(piece) + 1
                taken = []
        return codes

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


# The reasons that review_numbers = no leaves out.
NO_LABEL = ("unlabelled", "unlabelled_letters")

# What the safety net may find to be only a part of a longer number.
_NOT_FINAL = (*NO_LABEL, "ssn_label", "label", "column", "list")

# "_" anywhere in a name, and "-" unless it sits between two digits.
_NAME_JOINERS = re.compile(r"_|(?<!\d)-|-(?!\d)")

# Letters and digits joined by single dashes: ab-7654321.
_DASHED_NAME_RUN = re.compile(r"[^\W_]+(?:-[^\W_]+)+")


# The letters a number starts with: "SSN" in "SSN123.45.6789".
_WORD_AT_START = re.compile(r"[^\W\d_]+")

# A word joined to a number: "87654321-paid", "paid-87654321", "87654321paid". The
# letters of an account are 3 or fewer (as in _name_codes), or come first.
_WITH_A_WORD = re.compile(r"(?:-|\d)[^\W\d_]{4,}$|^[^\W\d_]{4,}-")


def _headers(number: Finding, column_header: str, columns: Sequence[ColumnCell]) -> List[str]:
    """The headings above number: its column's, and those of the PDF cells it is in."""
    return [column_header] + [c.header for c in columns
                              if c.start <= number.start and number.end <= c.end]


def _split(findings: List[Finding]) -> Tuple[List[Finding], List[Finding]]:
    """Return (what is replaced, what is only suspected): the heart of the tool.

    Replaced are SSNs and accounts in the dictionary, and nothing else.
    """
    replaced = [f for f in findings if f.kind == "ssn" or f.known]
    return replaced, [f for f in findings if not (f.kind == "ssn" or f.known)]


def _joined(suspected: List[Finding], longer: List[Finding]) -> List[Finding]:
    """suspected with the longer numbers holding an SSN put in.

    Where they share characters ("9988 7766 5-212-34-5678") they become one
    entry for all of it, so no part goes unlisted. Its reason is
    the longer number's, unless it also contains a dictionary account.
    """
    longer = _merged(longer)
    spans = SpanLookup(longer)
    out = [f for f in suspected if not spans.overlaps(f.start, f.end)]
    shared = [f for f in suspected if spans.overlaps(f.start, f.end)]
    return out + _merged(longer + shared)


def _merged(findings: List[Finding]) -> List[Finding]:
    """findings in text order, those that share characters made one."""
    merged: List[Finding] = []
    for item in sorted(findings, key=lambda f: f.start):
        if merged and item.start < merged[-1].end:
            last = merged.pop()
            reason = next((r for r in ("contains", "ssn_inside", "ssn_label")
                           if r in (last.reason, item.reason)),
                          item.reason if last.reason in NO_LABEL else last.reason)
            item = replace(last, end=max(last.end, item.end), reason=reason)
        merged.append(item)
    return merged


def _moved(finding: Finding, by: int) -> Finding:
    """The same finding, its position counted from by characters earlier."""
    return replace(finding, start=finding.start + by, end=finding.end + by)


def _overlaps_any(finding: Finding, others: List[Finding]) -> bool:
    """True if finding shares any character position with one of others."""
    return any(finding.start < o.end and o.start < finding.end for o in others)
