"""
The command line: `python -m scrubber <files or folders> [options]`.

WHERE IT SITS
    The top of the program. It wires settings, the dictionary, the file
    handlers and the report together.

DATA FLOW
    1. Read the command line and settings.ini (flags override the file).
    2. List the files to scrub (folders are searched, sub-folders included).
    3. Load the account dictionary (dictionary mode only).
    4. Scrub each file into a hidden staging folder inside the output folder.
       A file that fails is reported; the others carry on.
    5. Save new dictionary rows (once, with a backup).
    6. Only then move the scrubbed files from staging into the output folder.
    7. Print the report (and write --report CSV if asked).

KEY RULES
    * Original files are never written to. The run refuses to start if an
      output file would land on an input file.
    * Steps 5-6 order matters: scrubbed files reference new dictionary IDs, so
      they are only published once the dictionary holding those IDs is saved.
      If anything crashes before that, the staging folder is deleted and the
      dictionary is left untouched: no half-finished state.
    * Hidden files, Excel lock files (~$...), the dictionary and its backups,
      and the output folder itself are never scrubbed as inputs.

EXIT CODES
    0  every file scrubbed (or skipped with a reason)
    1  at least one file failed; the rest were scrubbed
    2  nothing was done: bad settings, bad dictionary, bad paths, or the
       dictionary could not be saved
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys
import tempfile
from pathlib import Path
from typing import List, Optional, Tuple

from scrubber.dictionary import AccountDictionary, DictionaryError
from scrubber.handlers import FileResult, handler_for, supported_extensions
from scrubber.report import FileReport, clean, format_report, safe_error, write_report_csv
from scrubber.scrub import TextScrubber
from scrubber.settings import (
    DEFAULT_SETTINGS_FILE,
    Settings,
    SettingsError,
    ensure_settings_file,
    load_settings,
)

EXIT_OK, EXIT_SOME_FAILED, EXIT_NOTHING_DONE = 0, 1, 2


class UsageError(Exception):
    """A problem with the paths given; nothing has been done yet."""


def build_parser() -> argparse.ArgumentParser:
    """The command-line options. Every option overrides settings.ini for one run."""
    parser = argparse.ArgumentParser(
        prog="python -m scrubber",
        description="Remove SSNs and account numbers from CSV, Excel, Word and PDF files. "
                    "Runs fully offline. Originals are never changed.")
    parser.add_argument("inputs", nargs="+", type=Path, help="files or folders to scrub")
    parser.add_argument("--settings", type=Path, help="settings file (default: settings.ini)")
    parser.add_argument("--dictionary", type=Path, help="Excel account dictionary")
    parser.add_argument("--out", type=Path, dest="output_folder", help="output folder")
    parser.add_argument("--mode", choices=("dictionary", "last3"), help="how to replace account numbers")
    parser.add_argument("--show-originals", action="store_true", default=None,
                        help="print full original numbers in the report (masked otherwise)")
    parser.add_argument("--report", type=Path, help="also write the report to this CSV file")
    parser.add_argument("--quiet", action="store_true", help="print only failures and the summary")
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    """Run the scrubber; return the exit code."""
    args = build_parser().parse_args(argv)
    try:
        settings = _load_settings(args)
        jobs = collect_jobs(args.inputs, settings)
        dictionary = _load_dictionary(settings)
    except (SettingsError, DictionaryError, UsageError) as exc:
        print(f"error: {clean(exc)}", file=sys.stderr)
        return EXIT_NOTHING_DONE

    if not jobs:
        print("No files to scrub.")
        return EXIT_OK

    scrubber = TextScrubber(settings, dictionary)
    settings.output_folder.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".scrubbing-", dir=settings.output_folder))
    try:
        reports = [_scrub_one(source, staging / relative, relative, scrubber)
                   for source, relative in jobs]

        dictionary_note = ""
        if dictionary is not None:
            try:
                new_rows = len(dictionary.new_rows)
                backup = dictionary.save(backup=settings.backup_dictionary)
            except (DictionaryError, OSError) as exc:
                print(f"error: dictionary not saved, so no scrubbed files were written: "
                      f"{safe_error(exc)}", file=sys.stderr)
                return EXIT_NOTHING_DONE
            if new_rows:
                dictionary_note = (f"Dictionary: {new_rows} new row{'s' if new_rows != 1 else ''} "
                                   f"added to {settings.dictionary}")
                if backup:
                    dictionary_note += f" (backup: {backup.name})"

        _publish(staging, settings.output_folder)
    finally:
        shutil.rmtree(staging, ignore_errors=True)

    header = (f"Scrubbing {len(jobs)} file{'s' if len(jobs) != 1 else ''} with "
              f"{settings.settings_file.name} "
              + (f"(dictionary: {settings.dictionary})" if dictionary else "(mode: last3)"))
    print(format_report(reports, header=header, output_folder=str(settings.output_folder),
                        show_originals=settings.show_originals, quiet=args.quiet,
                        dictionary_note=dictionary_note))
    if args.report:
        write_report_csv(args.report, reports, settings.show_originals)

    return EXIT_SOME_FAILED if any(r.error for r in reports) else EXIT_OK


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


def _load_dictionary(settings: Settings) -> Optional[AccountDictionary]:
    """Load the dictionary in dictionary mode; None in last3 mode."""
    if settings.mode != "dictionary":
        return None
    return AccountDictionary.load(settings.dictionary, settings.new_id_prefix, settings.new_id_digits)


def collect_jobs(inputs: List[Path], settings: Settings) -> List[Tuple[Path, Path]]:
    """List (source file, output path relative to the output folder) pairs.

    Files given directly keep just their name; files found in a folder keep
    their path inside that folder. Raises UsageError for missing inputs, an
    output folder equal to an input folder, or two inputs that would write
    the same output file.
    """
    output = settings.output_folder.resolve()
    jobs: List[Tuple[Path, Path]] = []
    for given in inputs:
        path = given.expanduser()
        if not path.exists():
            raise UsageError(f"not found: {given}")
        if path.is_dir():
            if path.resolve() == output:
                raise UsageError("the output folder can't be the folder being scrubbed")
            for source in _walk(path, settings):
                jobs.append((source, source.relative_to(path)))
        elif not _is_excluded(path, settings):
            jobs.append((path, Path(path.name)))

    seen = {}
    for source, relative in jobs:
        target = (output / relative).resolve()
        if target == source.resolve():
            raise UsageError(f"output would overwrite the original: {source}")
        if target in seen:
            raise UsageError(f"two inputs would write the same output file: {relative}")
        seen[target] = source
    return jobs


def _walk(folder: Path, settings: Settings) -> List[Path]:
    """Every file under folder, sorted, minus excluded ones. Symlinks aren't followed."""
    output = settings.output_folder.resolve()
    found = []
    for root, dirs, files in os.walk(folder):
        root_path = Path(root)
        # Prune hidden folders and the output folder in place, so os.walk
        # doesn't go into them.
        dirs[:] = sorted(d for d in dirs
                         if not d.startswith(".") and (root_path / d).resolve() != output)
        for name in sorted(files):
            path = root_path / name
            if not path.is_symlink() and not _is_excluded(path, settings):
                found.append(path)
    return found


def _is_excluded(path: Path, settings: Settings) -> bool:
    """Files that are never inputs: hidden, Excel lock files, the dictionary and its backups."""
    name = path.name
    if name.startswith(".") or name.startswith("~$"):
        return True
    dictionary = settings.dictionary
    if path.resolve() == dictionary.resolve():
        return True
    if path.parent.resolve() == dictionary.parent.resolve() and name.startswith(dictionary.stem + ".backup-"):
        return True
    return False


def _scrub_one(source: Path, target: Path, name: Path, scrubber: TextScrubber) -> FileReport:
    """Scrub one file into its staging path; never raises."""
    handler = handler_for(source)
    if handler is None:
        return FileReport(str(name), FileResult(
            skipped=f"unsupported file type (supported: {', '.join(supported_extensions())})"))
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        result = handler(source, target, scrubber)
    except Exception as exc:  # one bad file must not stop the run
        target.unlink(missing_ok=True)
        return FileReport(str(name), error=f"{type(exc).__name__}: {exc}")
    if result.skipped:
        target.unlink(missing_ok=True)  # nothing unscrubbed reaches the output
    return FileReport(str(name), result)


def _publish(staging: Path, output: Path) -> None:
    """Move every staged file into the output folder, keeping sub-folders."""
    for root, _dirs, files in os.walk(staging):
        for name in files:
            staged = Path(root) / name
            final = output / staged.relative_to(staging)
            final.parent.mkdir(parents=True, exist_ok=True)
            os.replace(staged, final)
