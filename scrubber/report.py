"""
Builds the report of every change made, for the screen and an optional CSV.

WHERE IT SITS
    cli.py collects one FileReport per input file and hands the list to
    format_report() (printed) and write_report_csv() (--report file).

DATA FLOW
    FileReport(name, FileResult or error)
      -> one line per Replacement: location, kind, original (masked), new value
      -> warnings, skipped files and failures
      -> a summary line with totals

KEY RULES
    * Originals are masked (SSN: last 4 digits, account: last 3) unless
      show_originals is True, and then a warning line says so.
    * Every piece of text from a document (file names, sheet names, error
      messages) has control characters removed before printing, so a
      malicious file name can't send escape codes to the terminal.
    * Error messages also have long digit runs blanked out, in case a library
      error quotes document content.
    * CSV cells that a spreadsheet would run as a formula (starting with =, +,
      -, @) are prefixed with ' so opening the report is safe.
"""

from __future__ import annotations

import csv
import re
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional

from scrubber.handlers import FileResult
from scrubber.scrub import Replacement, mask_account, mask_ssn

KIND_LABEL = {"ssn": "SSN", "account": "account"}


@dataclass
class FileReport:
    """The outcome for one input file.

    name    the file's path as shown to the user (relative where possible)
    result  the handler's FileResult (None if the handler failed)
    error   a short, safe error message when the file failed
    """

    name: str
    result: Optional[FileResult] = None
    error: Optional[str] = None


def clean(text: str) -> str:
    """Remove control characters (escape codes, newlines) from text for display."""
    return "".join(ch if ch.isprintable() else "?" for ch in str(text))


def safe_error(text: str) -> str:
    """Clean an error message and blank out any run of 4+ digits."""
    return re.sub(r"\d[\d\- ]{2,}\d", "[number]", clean(text))


def shown_original(record: Replacement, show_originals: bool) -> str:
    """The original value as the report shows it (masked by default)."""
    if show_originals:
        return clean(record.original)
    return mask_ssn(record.original) if record.kind == "ssn" else mask_account(clean(record.original))


def format_report(reports: List[FileReport], *, header: str, output_folder: str,
                  show_originals: bool, quiet: bool = False,
                  dictionary_note: str = "") -> str:
    """Return the full printable report as one string.

    header           first line (which settings/dictionary were used)
    output_folder    shown at the end
    quiet            only failures and the summary
    dictionary_note  line about new dictionary rows (may be empty)
    """
    lines: List[str] = []
    if not quiet:
        lines.append(header)
        if show_originals:
            lines.append("WARNING: full original numbers are shown below (--show-originals).")
        lines.append("")

    for report in reports:
        name = clean(report.name)
        if report.error is not None:
            lines.append(f"{name}   FAILED: {safe_error(report.error)}")
            continue
        result = report.result
        if quiet:
            continue
        if result.skipped:
            lines.append(f"{name}   SKIPPED: {clean(result.skipped)}")
            continue
        lines.append(name)
        if not result.replacements:
            lines.append("  (nothing to scrub)")
        rows = [(clean(r.location), KIND_LABEL[r.kind], shown_original(r, show_originals),
                 clean(r.replacement), "  (new, added to dictionary)" if r.new_id else "")
                for r in result.replacements]
        if rows:
            # Line the columns up within each file.
            w_loc = max(len(r[0]) for r in rows)
            w_kind = max(len(r[1]) for r in rows)
            w_orig = max(len(r[2]) for r in rows)
            for loc, kind, orig, new, note in rows:
                lines.append(f"  {loc:<{w_loc}}  {kind:<{w_kind}}  {orig:<{w_orig}} -> {new}{note}")
        for warning in result.warnings:
            lines.append(f"  warning: {clean(warning)}")
        lines.append("")

    lines.append(_summary(reports))
    if dictionary_note:
        lines.append(dictionary_note)
    lines.append(f"Output: {clean(output_folder)}")
    return "\n".join(lines)


def _summary(reports: List[FileReport]) -> str:
    """One line with file counts and replacement totals."""
    scrubbed = sum(1 for r in reports if r.result and not r.result.skipped)
    skipped = sum(1 for r in reports if r.result and r.result.skipped)
    failed = sum(1 for r in reports if r.error is not None)
    records = [x for r in reports if r.result for x in r.result.replacements]
    ssns = sum(1 for x in records if x.kind == "ssn")
    accounts = sum(1 for x in records if x.kind == "account")
    new_ids = len({x.replacement for x in records if x.new_id})  # distinct IDs

    files = f"{scrubbed} scrubbed, {skipped} skipped"
    if failed:
        files += f", {failed} failed"
    counts = f"{ssns} SSN{'s' if ssns != 1 else ''}, {accounts} account number{'s' if accounts != 1 else ''}"
    if new_ids:
        counts += f" ({new_ids} new ID{'s' if new_ids != 1 else ''} added)"
    return f"Summary: {files} | {counts}"


def _csv_safe(value: str) -> str:
    """Stop spreadsheets from running a cell as a formula."""
    return "'" + value if value[:1] in ("=", "+", "-", "@", "\t", "\r") else value


def write_report_csv(path: Path, reports: List[FileReport], show_originals: bool) -> None:
    """Write the report as a CSV file (one row per change, skip or failure)."""
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["file", "location", "type", "original", "replacement", "note"])
        for report in reports:
            name = clean(report.name)
            if report.error is not None:
                writer.writerow([_csv_safe(name), "", "", "", "", _csv_safe("FAILED: " + safe_error(report.error))])
                continue
            result = report.result
            if result.skipped:
                writer.writerow([_csv_safe(name), "", "", "", "", _csv_safe("SKIPPED: " + clean(result.skipped))])
                continue
            for r in result.replacements:
                writer.writerow([_csv_safe(v) for v in (
                    name, clean(r.location), KIND_LABEL[r.kind], shown_original(r, show_originals),
                    clean(r.replacement), "new ID" if r.new_id else "")])
            for warning in result.warnings:
                writer.writerow([_csv_safe(name), "", "", "", "", _csv_safe("warning: " + clean(warning))])
