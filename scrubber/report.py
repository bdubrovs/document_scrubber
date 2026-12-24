"""
Builds the report of every change made, for the screen and an optional CSV.

WHERE IT SITS
    cli.py hands the run's FileReports (one per input file) and Suspects (one
    per suspected number, see suspects.py) to format_report() (printed) and
    write_report_csv() (--report file), and the Suspects to
    save_suspects_list() (the Excel list beside the dictionary). The page
    (ui.py) uses readable_note() and the masking helpers for its own results.

DATA FLOW
    FileReport(name, FileResult or error)
      -> one line per Replacement: location, kind, original (masked), new value
      -> warnings, skipped files and failures
    Suspects of the whole run
      -> one block after the files, grouped by how sure we are, with the
         reason and the first places of each number
      -> a summary line with totals, then a warning about what is still
         readable in the scrubbed copies

KEY RULES
    * Originals are masked (SSN: last 4 digits, account: last 3) unless
      show_originals is True, and then a warning line says so.
    * A suspected number can also be part of a file name, a sheet name or a
      column header, which the report quotes. shown_text() masks it there too,
      for files that failed or were skipped as well.
    * Every piece of text from a document (file names, sheet names, error
      messages) has control characters removed before printing, so a
      malicious file name can't send escape codes to the terminal.
    * Error messages also have long digit runs blanked out, in case a library
      error quotes document content.
    * CSV cells that a spreadsheet would run as a formula (starting with =, +,
      -, @) are prefixed with ' so opening the report is safe.
    * No suspected number is dropped in silence: wherever a list stops short,
      a line says how many more there are. In the CSV only the unsure numbers
      are ever cut; likely accounts and possible SSNs are all there.
    * The warning is printed even with --quiet.
    * The Excel list is the one place with FULL suspected numbers, so the
      owner can copy them into the dictionary. Only its owner can open it
      (on macOS and Linux), every cell is text, never a formula, and each run
      replaces or removes it.
"""

from __future__ import annotations

import csv
import os
import re
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Set

import openpyxl
from openpyxl.cell import WriteOnlyCell

from scrubber.detectors import account_key, normalize_separators
from scrubber.handlers import FileResult
from scrubber.scrub import Replacement, mask_account, mask_ssn
from scrubber.suspects import GROUPS, MAX_PLACES, REASON_TEXT, Sighting, Suspect, in_group

KIND_LABEL = {"ssn": "SSN", "account": "account"}

# Each group's heading on the screen, and its row type in the CSV.
GROUP_HEADING = {"likely": "Likely accounts", "possible_ssn": "Possible SSNs", "unsure": "Unsure"}
GROUP_TYPE = {"likely": "suspected account", "possible_ssn": "possible SSN", "unsure": "long number"}

# A piece of a number: letters and digits with nothing between them.
_PIECE = re.compile(r"[^\W_]+")
_DIGITS = re.compile(r"\d+")
# What may join two pieces of one number, in a name or in a text.
_JOINERS = frozenset("-_/\\ ")
# Most pieces one number is read across: the longest account number allowed
# (settings max_digits) with something between all of its digits.
_MAX_PIECES = 30
# Shorter text is never masked: a mask shows 3 characters anyway, and "row 12"
# must stay when the account number 0000012 is listed.
_SHORTEST_HIDDEN = 4

# Most numbers printed per group; a line then says how many more there are.
SCREEN_ROWS = 50
# Most places printed for one number.
SCREEN_PLACES = 3
# Most unsure numbers in the CSV. The other two groups are never cut there.
MAX_UNSURE_ROWS = 1000

# Excel sheets end at row 1,048,576; the list stops a little earlier.
MAX_LIST_ROWS = 1_000_000
# A half-written list older than this belongs to no running program.
OLD_PART_SECONDS = 60 * 60
LIST_NOTE = ("FULL numbers, still readable in the scrubbed copies. Keep this file private. "
             "The next command-line run replaces it.")
LIST_HEADERS = ("Account Number", "Account ID", "Why", "Group", "Files", "Where", "Places")
LIST_WIDTHS = (24, 14, 34, 16, 34, 60, 8)
LIST_HELP = (
    "1. On the sheet Suspected, find the rows that really are account numbers.",
    "2. Copy their columns A and B to the bottom of the Accounts sheet in your dictionary, "
    "under the same two headers. Save and close it.",
    "3. Run the scrubber again on the original files. Those accounts are now replaced.",
    "Never add an SSN to the dictionary. A possible SSN has no ID here for that reason.",
    "A number that contains an account of yours, or has letters before it, has no ID either: "
    "look at the document first, since the account may be written differently.",
    "The IDs are suggestions for the dictionary as it was during the run. Once you add other "
    "rows to it, run again for a fresh list before you copy more.",
    "Numbers you don't add are listed again after the next run.",
)


@dataclass
class FileReport:
    """The outcome for one input file.

    name      the file's path as shown to the user (relative where possible)
    result    the handler's FileResult (None if the handler failed)
    error     a short, safe error message when the file failed
    suspects  suspected numbers left unchanged: in the file's name, then in
              its text. A file that failed or was skipped has only the first.
    """

    name: str
    result: Optional[FileResult] = None
    error: Optional[str] = None
    suspects: List[Sighting] = field(default_factory=list)

    @property
    def copied(self) -> bool:
        """True if a scrubbed copy was made (the file didn't fail and wasn't skipped)."""
        return self.error is None and self.result is not None and not self.result.skipped


def clean(text: str) -> str:
    """Remove control characters (escape codes, newlines) from text for display."""
    return "".join(ch if ch.isprintable() else "?" for ch in str(text))


def safe_error(text: str) -> str:
    """Clean an error message and blank out any run of 4+ digits."""
    return re.sub(r"\d[\d\- ]{2,}\d", "[number]", clean(text))


def hide_numbers(text: str, keys: Set[str]) -> str:
    """Mask every number in text whose account_key is in keys.

    Matches the way accounts are compared everywhere, not letter for letter:
    other leading zeros, dashes, spaces and capitals are the same number. In
    names "_", "/" and "\\" stand between numbers too, and "." or "," between two
    digits ("44332211.2026" is listed as one number). So the text is read as
    pieces, and pieces with a single joiner between them are tried together,
    the longest match first ("x-ab-1234567" holds AB1234567). Only whole
    pieces match, but a digits-only number also matches a whole run of digits
    glued to letters ("Stmt87654321"). A listed number is never masked inside
    more digits.
    """
    if not keys:
        return text
    # The same length as text, so positions fit both.
    pieces = [m.span() for m in _PIECE.finditer(text)]
    joiners = normalize_separators(text)
    out, done, first = [], 0, 0
    while first < len(pieces):
        start, matched = pieces[first][0], 0
        for last in range(first, min(len(pieces), first + _MAX_PIECES)):
            if last > first:
                gap = joiners[pieces[last - 1][1]:pieces[last][0]]
                in_number = gap in (".", ",") and joiners[pieces[last - 1][1] - 1].isdecimal() \
                    and joiners[pieces[last][0]].isdecimal()
                if len(gap) != 1 or not (gap in _JOINERS or in_number):
                    break  # these two pieces can't be one number
            whole = text[start:pieces[last][1]]
            if (sum(ch.isalnum() for ch in whole) >= _SHORTEST_HIDDEN
                    and any(ch.isdecimal() for ch in whole) and account_key(whole) in keys):
                matched = last - first + 1  # keep going: a longer one wins
        if not matched:
            # Its digits by themselves, between letters: only digits-only keys fit.
            for run in _DIGITS.finditer(text, *pieces[first]):
                if len(run.group(0)) >= _SHORTEST_HIDDEN and account_key(run.group(0)) in keys:
                    out += [text[done:run.start()], mask_account(run.group(0))]
                    done = run.end()
        if matched:
            end = pieces[first + matched - 1][1]
            out += [text[done:start], mask_account(text[start:end])]
            done = end
        first += matched or 1
    return "".join(out) + text[done:]


def hidden_keys(reports: Iterable[FileReport]) -> Set[str]:
    """The account_key of every suspected number in the run, for hide_numbers.

    Files that failed or were skipped count too: the report shows their names.
    """
    return {account_key(s.original) for report in reports for s in report.suspects}


def shown_text(reports: Iterable[FileReport], show_originals: bool) -> Callable[[str], str]:
    """A function that makes a name, place or message ready to show.

    Unless originals are shown, it masks the suspected numbers of the whole run
    in the text. It also cleans it.
    """
    keys = set() if show_originals else hidden_keys(reports)
    # Cleaned last: it turns the non-breaking space in "4433 2211" into a "?".
    return lambda text: clean(hide_numbers(str(text), keys))


def shown_original(record: Replacement, show_originals: bool) -> str:
    """The original value as the report shows it (masked by default)."""
    if show_originals:
        return clean(record.original)
    return mask_ssn(record.original) if record.kind == "ssn" else mask_account(clean(record.original))


def shown_number(number: str, show_originals: bool) -> str:
    """A suspected number as the report shows it (masked by default)."""
    return clean(number) if show_originals else mask_account(clean(number))


def _count(number: int, one: str, many: str) -> str:
    """The number with the right word: "1 possible SSN", "2 possible SSNs"."""
    return f"{number} {one if number == 1 else many}"


def _unsure_note(number: int) -> str:
    """The line about numbers that are probably no accounts, labelled or not."""
    return f"{_count(number, 'long number', 'long numbers')} left unchanged; check the list."


def readable_note(suspects: Sequence[Suspect]) -> str:
    """What to warn about after a run, or "" when nothing suspicious is left.

    Likely accounts and possible SSNs give a warning. When there are only
    numbers we are unsure about, the text is milder.
    """
    likely, ssns, unsure = (len(in_group(suspects, group)) for group in GROUPS)
    counts = []
    if likely:
        counts.append(_count(likely, "likely account number", "likely account numbers"))
    if ssns:
        counts.append(_count(ssns, "possible SSN", "possible SSNs"))
    if counts:
        return (f"WARNING: {' and '.join(counts)} {'is' if likely + ssns == 1 else 'are'} "
                f"STILL READABLE in the scrubbed copies.")
    return _unsure_note(unsure) if unsure else ""


def _more_places(number: int) -> str:
    """" (+2 more places)" after a list of places that stops short, else ""."""
    return f" (+{_count(number, 'more place', 'more places')})" if number > 0 else ""


def _suspect_lines(suspects: Sequence[Suspect], show_originals: bool,
                   shown: Callable[[str], str]) -> List[str]:
    """The block listing the suspected numbers of the whole run.

    shown  what shown_text() gave for this run
    """
    lines = ["Suspected account numbers: NOT replaced"]
    for group in GROUPS:
        members = in_group(suspects, group)
        if not members:
            continue
        lines.append(f"  {GROUP_HEADING[group]} ({len(members)})")
        rows = []
        for suspect in members[:SCREEN_ROWS]:
            places = suspect.places[:SCREEN_PLACES]
            where = "; ".join(f"{shown(name)}: {shown(location)}" for name, location in places)
            rows.append((shown_number(suspect.number, show_originals), REASON_TEXT[suspect.reason],
                         where + _more_places(suspect.count - len(places))))
        # Line the columns up within each group.
        w_number = max(len(number) for number, _, _ in rows)
        w_reason = max(len(reason) for _, reason, _ in rows)
        for number, reason, where in rows:
            lines.append(f"    {number:<{w_number}}  {reason:<{w_reason}}   {where}")
        if len(members) > SCREEN_ROWS:
            lines.append(f"    ...and {len(members) - SCREEN_ROWS} more, also still readable")
    return lines


def format_report(reports: List[FileReport], *, header: str, output_folder: str,
                  show_originals: bool, quiet: bool = False,
                  suspects: Sequence[Suspect] = (), list_note: str = "") -> str:
    """Return the full printable report as one string.

    header           first line (which settings/dictionary were used)
    output_folder    shown at the end
    quiet            only failures, the summary and the warning
    suspects         the run's suspected numbers, as collect_suspects gives them
    list_note        where the Excel list is (may be empty); shown with quiet too
    """
    shown = shown_text(reports, show_originals)
    lines: List[str] = []
    if not quiet:
        lines.append(header)
        if show_originals:
            lines.append("WARNING: full original numbers are shown below (--show-originals).")
        lines.append("")

    for report in reports:
        name = shown(report.name)
        if report.error is not None:
            lines.append(f"{name}   FAILED: {shown(safe_error(report.error))}")
            continue
        result = report.result
        if quiet:
            continue
        if result.skipped:
            lines.append(f"{name}   SKIPPED: {shown(result.skipped)}")
            continue
        lines.append(name)
        if not result.replacements:
            lines.append("  (nothing replaced)")
        rows = [(shown(r.location), KIND_LABEL[r.kind], shown_original(r, show_originals),
                 clean(r.replacement))
                for r in result.replacements]
        if rows:
            # Line the columns up within each file.
            w_loc = max(len(r[0]) for r in rows)
            w_kind = max(len(r[1]) for r in rows)
            w_orig = max(len(r[2]) for r in rows)
            for loc, kind, orig, new in rows:
                lines.append(f"  {loc:<{w_loc}}  {kind:<{w_kind}}  {orig:<{w_orig}} -> {new}")
        for warning in result.warnings:
            lines.append(f"  warning: {shown(warning)}")
        lines.append("")

    if suspects and not quiet:
        if lines[-1]:
            lines.append("")  # a failed or skipped file leaves no empty line
        lines += _suspect_lines(suspects, show_originals, shown) + [""]

    lines.append(_summary(reports))
    note = readable_note(suspects)
    if note:
        lines.append(note)
    unsure = len(in_group(suspects, "unsure"))
    if quiet and unsure and unsure < len(suspects):
        # The warning leaves these out, and with quiet no list shows them.
        lines.append(_unsure_note(unsure))
    if list_note:
        lines.append(list_note)
    lines.append(f"Output: {clean(output_folder)}")
    return "\n".join(lines)


def _summary(reports: List[FileReport]) -> str:
    """One line with file counts and replacement totals."""
    scrubbed = sum(1 for r in reports if r.copied)
    skipped = sum(1 for r in reports if r.result and r.result.skipped)
    failed = sum(1 for r in reports if r.error is not None)
    records = [x for r in reports if r.result for x in r.result.replacements]
    ssns = sum(1 for x in records if x.kind == "ssn")
    accounts = sum(1 for x in records if x.kind == "account")

    files = f"{scrubbed} scrubbed, {skipped} skipped"
    if failed:
        files += f", {failed} failed"
    counts = f"{ssns} SSN{'s' if ssns != 1 else ''}, {accounts} account number{'s' if accounts != 1 else ''}"
    return f"Summary: {files} | {counts}"


def _csv_safe(value: str) -> str:
    """Stop spreadsheets from running a cell as a formula."""
    return "'" + value if value[:1] in ("=", "+", "-", "@", "\t", "\r") else value


def write_report_csv(path: Path, reports: List[FileReport], suspects: Sequence[Suspect],
                     show_originals: bool) -> None:
    """Write the report as a CSV file.

    One row per change, warning, skip or failure, file by file; then one row
    per suspected number and file it is in, in the order of suspects.
    """
    shown = shown_text(reports, show_originals)
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["file", "location", "type", "original", "replacement", "note"])
        for report in reports:
            name = shown(report.name)
            if report.error is not None:
                writer.writerow([_csv_safe(name), "", "", "", "", _csv_safe("FAILED: " + shown(safe_error(report.error)))])
                continue
            result = report.result
            if result.skipped:
                writer.writerow([_csv_safe(name), "", "", "", "", _csv_safe("SKIPPED: " + shown(result.skipped))])
                continue
            for r in result.replacements:
                writer.writerow([_csv_safe(v) for v in (
                    name, shown(r.location), KIND_LABEL[r.kind], shown_original(r, show_originals),
                    clean(r.replacement), "")])
            for warning in result.warnings:
                writer.writerow([_csv_safe(name), "", "", "", "", _csv_safe("warning: " + shown(warning))])
        for row in _suspect_rows(reports, suspects, show_originals, shown):
            writer.writerow([_csv_safe(value) for value in row])


def _suspect_rows(reports: List[FileReport], suspects: Sequence[Suspect],
                  show_originals: bool, shown: Callable[[str], str]) -> List[List[str]]:
    """The CSV rows for the suspected numbers: one per number and file.

    shown  what shown_text() gave for this run

    The files come from the reports, not from Suspect.places: that list stops
    after MAX_PLACES, so files after it would be left out in silence.
    """
    # account_key -> file name -> the places in that file.
    places: Dict[str, Dict[str, List[str]]] = {}
    for report in reports:
        if not report.copied:
            continue  # no copy, so nothing is readable in it
        for sighting in report.suspects:
            files = places.setdefault(account_key(sighting.original), {})
            files.setdefault(report.name, []).append(sighting.location)

    unsure = in_group(suspects, "unsure")
    left_out = unsure[MAX_UNSURE_ROWS:]
    rows = []
    for suspect in [s for s in suspects if s.group != "unsure"] + unsure[:MAX_UNSURE_ROWS]:
        for name, locations in places.get(suspect.key, {}).items():
            where = [shown(location) for location in locations[:MAX_PLACES]]
            rows.append([shown(name), "; ".join(where) + _more_places(len(locations) - len(where)),
                         GROUP_TYPE[suspect.group], shown_number(suspect.number, show_originals),
                         "", f"STILL READABLE: {REASON_TEXT[suspect.reason]}"])
    if left_out:
        rows.append(["", "", GROUP_TYPE["unsure"], "", "",
                     f"...and {len(left_out)} more, also still readable"])
    return rows


def save_suspects_list(path: Path, suspects: Sequence[Suspect]) -> bool:
    """Write the Excel list of suspected accounts; return True if there is one.

    With no suspects an earlier list is deleted, since it would be about
    another run. So are half-written ones a crashed run left. Raises OSError if
    the file can't be written; the earlier list is then still there.
    """
    prefix = f".{path.stem}-"  # .accounts.suspected-
    _remove_old_parts(path.parent, prefix)
    if not suspects:
        path.unlink(missing_ok=True)
        return False
    # Hidden, so it is never an input, and readable only by its owner.
    handle, name = tempfile.mkstemp(prefix=prefix, suffix=".xlsx", dir=path.parent)
    os.close(handle)
    try:
        _suspects_workbook(suspects).save(name)
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)  # only still there if something failed
    return True


def _remove_old_parts(folder: Path, prefix: str) -> None:
    """Delete the half-written lists of this dictionary that a crash left behind.

    They hold full numbers. Only ones over an hour old go: a younger one may be
    another run's, still being written.
    """
    for path in folder.iterdir():
        # What mkstemp puts between prefix and suffix: 8 letters, digits or "_".
        if re.fullmatch(re.escape(prefix) + r"[a-z0-9_]{8}\.xlsx", path.name):
            try:
                if time.time() - path.lstat().st_mtime > OLD_PART_SECONDS:
                    path.unlink()
            except OSError:
                pass  # gone already, or in use


def _suspects_workbook(suspects: Sequence[Suspect]) -> openpyxl.Workbook:
    """The Excel list: the numbers on one sheet, how to use them on another."""
    # Write-only: rows go straight to disk, so a long list needs little memory.
    workbook = openpyxl.Workbook(write_only=True)
    sheet = workbook.create_sheet("Suspected")
    sheet.freeze_panes = "A3"
    for column, width in zip("ABCDEFG", LIST_WIDTHS):
        sheet.column_dimensions[column].width = width

    def row(*values) -> List[WriteOnlyCell]:
        """Cells holding values as plain text, except for counts."""
        cells = []
        for column, value in enumerate(values):
            cell = WriteOnlyCell(sheet, value=value if isinstance(value, int) else clean(value))
            if not isinstance(value, int):
                cell.data_type = "s"  # "=1+1" stays text instead of a formula
            if column == 0:
                cell.number_format = "@"  # so copied numbers keep their zeros
            cells.append(cell)
        return cells

    sheet.append(row(LIST_NOTE))
    sheet.append(row(*LIST_HEADERS))
    unsure = in_group(suspects, "unsure")
    listed = [s for s in suspects if s.group != "unsure"] + unsure[:MAX_UNSURE_ROWS]
    listed = listed[:MAX_LIST_ROWS]
    for s in listed:
        where = "; ".join(f"{name}: {place}" for name, place in s.places)
        sheet.append(row(s.number, s.suggested_id, REASON_TEXT[s.reason], GROUP_TYPE[s.group],
                         "; ".join(dict.fromkeys(name for name, _ in s.places)),
                         where + _more_places(s.count - len(s.places)), s.count))
    left_out = len(suspects) - len(listed)
    if left_out:
        # Not in columns A or B, which people copy into the dictionary.
        sheet.append(row("", "", f"...and {left_out} more, also still readable"))
    help_sheet = workbook.create_sheet("How to use")
    help_sheet.column_dimensions["A"].width = 110
    for line in LIST_HELP:
        help_sheet.append([line])
    return workbook
