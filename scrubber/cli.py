"""
The command line: `python -m scrubber <files or folders> [options]`.

WHERE IT SITS
    One of two front ends (the other is the local page, ui.py). Both hand
    the actual work to run.run_scrub(), so they behave the same.

DATA FLOW
    1. Read the command line and settings.ini (flags override the file).
    2. run_scrub() does the run: dictionary, names, path checks, scrubbing
       into staging, publishing (see run.py for each step).
    3. Write the Excel list of suspected accounts beside the dictionary, or
       delete an earlier one if this run found none.
    4. Print the report, with the suspected numbers that are still readable
       (and write --report CSV if asked).

KEY RULES
    * All the safety rules (originals and dictionary never written, protected
      paths, nothing published half-way) live in run.py.
    * Every option overrides settings.ini for this run only.

EXIT CODES
    0  every file scrubbed (or skipped with a reason)
    1  at least one file failed (the rest were scrubbed), or the --report
       file or the Excel list couldn't be written
    2  nothing was done: bad settings, bad dictionary or bad paths
    3  as 0, but likely account numbers, or a number with the same digits as an
       SSN replaced elsewhere in the run, are still readable in the scrubbed
       copies (the report lists them)
    130  stopped with Ctrl+C before the run finished (a short message is
       printed instead of Python's traceback)
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import List, Optional

from scrubber.report import clean, format_report, safe_error, save_suspects_list, write_report_csv
from scrubber.run import EXIT_NOTHING_DONE, EXIT_OK, EXIT_SOME_FAILED, run_scrub
from scrubber.settings import (
    DEFAULT_SETTINGS_FILE,
    Settings,
    SettingsError,
    ensure_settings_file,
    load_settings,
)
from scrubber.suspects import suspects_path

# The usual exit code for a program stopped with Ctrl+C.
EXIT_INTERRUPTED = 130


def build_parser() -> argparse.ArgumentParser:
    """The command-line options. Every option overrides settings.ini for one run."""
    parser = argparse.ArgumentParser(
        prog="python -m scrubber",
        description="Remove SSNs and the account numbers in your dictionary from CSV, Excel, "
                    "Word and PDF files. Other suspected account numbers are listed. "
                    "Runs fully offline. Originals are never changed.")
    parser.add_argument("inputs", nargs="+", type=Path, help="files or folders to scrub")
    parser.add_argument("--settings", type=Path, help="settings file (default: settings.ini)")
    parser.add_argument("--dictionary", type=Path, help="Excel account dictionary")
    parser.add_argument("--out", type=Path, dest="output_folder", help="output folder")
    parser.add_argument("--mode", choices=("dictionary", "last3"),
                        help="replace accounts in the dictionary with their IDs, or keep only "
                             "their last 3 digits")
    parser.add_argument("--show-originals", action=argparse.BooleanOptionalAction, default=None,
                        help="print full original numbers in the report (masked otherwise); "
                             "--no-show-originals masks them even if settings.ini says yes")
    parser.add_argument("--report", type=Path, help="also write the report to this CSV file")
    parser.add_argument("--quiet", action="store_true", help="print only failures, the summary and warnings")
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    """Run the scrubber; return the exit code."""
    args = build_parser().parse_args(argv)
    try:
        settings = _load_settings(args)
        result = run_scrub(args.inputs, settings, args.report)
    except SettingsError as exc:
        print(f"error: {clean(exc)}", file=sys.stderr)
        return EXIT_NOTHING_DONE
    except KeyboardInterrupt:
        print("\nStopped (Ctrl+C) before the run finished; run it again to finish. Originals "
              "are never changed, and scrubbed files only reach the output folder at the end "
              "of a run.", file=sys.stderr)
        return EXIT_INTERRUPTED
    if result.error:
        print(f"error: {result.error}", file=sys.stderr)
        return result.exit_code
    if not result.reports:
        print("No files to scrub.")
        return EXIT_OK

    count = len(result.reports)
    header = (f"Scrubbing {count} file{'s' if count != 1 else ''} with "
              f"{settings.settings_file.name} "
              f"(dictionary: {settings.dictionary}{', last 3 digits' if settings.mode == 'last3' else ''})")
    list_path, list_note, code = suspects_path(settings.dictionary), "", result.exit_code
    try:
        # With no new copies the earlier list still tells about the ones there.
        if (any(report.copied for report in result.reports)
                and save_suspects_list(list_path, result.suspects)):
            list_note = f"Full list: {clean(list_path)} (holds FULL numbers: keep it private)"
        list_error = ""
    except OSError as exc:  # for example the earlier list is open in Excel on Windows
        list_error = f"error: list of suspected accounts not written: {safe_error(exc)}"
        code = EXIT_SOME_FAILED
    print(format_report(result.reports, header=header, output_folder=str(settings.output_folder),
                        show_originals=settings.show_originals, quiet=args.quiet,
                        suspects=result.suspects, list_note=list_note))
    if list_error:
        print(list_error, file=sys.stderr)
    if args.report:
        try:
            write_report_csv(args.report, result.reports, result.suspects, settings.show_originals)
        except OSError as exc:
            # Checked up front, but the folder could vanish during the run.
            # The scrubbed files are already published, so this is exit 1.
            print(f"error: report not written: {safe_error(exc)}", file=sys.stderr)
            return EXIT_SOME_FAILED

    return code


def _load_settings(args) -> Settings:
    """Load --settings, or settings.ini (created from the example if missing)."""
    path = args.settings
    if path is None:
        path = DEFAULT_SETTINGS_FILE
        if ensure_settings_file(path):
            print(f"Created {path.name} from settings.example.ini; edit it to change defaults.")
    overrides = {"dictionary": args.dictionary, "output_folder": args.output_folder,
                 "mode": args.mode, "show_originals": args.show_originals}
    return load_settings(path, overrides)
