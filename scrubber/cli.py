"""
The command line: `python -m scrubber <files or folders> [options]`.

WHERE IT SITS
    The top of the program. It wires settings, the dictionary, the file
    handlers and the report together.

DATA FLOW
    1. Read the command line and settings.ini (flags override the file).
    2. Load the account dictionary (dictionary mode only).
    3. List the files to scrub (folders are searched, sub-folders included).
    4. Dictionary mode: a discovery pass reads every file once, so each new
       account number has its ID before any file is written (see _discover).
    5. Scrub file and folder names, then check that no write can land on a
       protected file. Scrub each file into a hidden staging folder inside
       the output folder.
       A file that fails is reported; the others carry on.
    6. Save new dictionary rows (once, with a backup).
    7. Only then move the scrubbed files from staging into the output folder.
    8. Print the report (and write --report CSV if asked).

KEY RULES
    * Original files are never written to. The run refuses to start if an
      output file or the --report file would land on an input file, the
      dictionary (or its lock/backups) or the settings file.
    * SSNs and account numbers in file and folder names are scrubbed too, so
      the output folder and the report never show them.
    * Steps 6-7 order matters: scrubbed files reference new dictionary IDs, so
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
import re
import shutil
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional

from scrubber.dictionary import AccountDictionary, DictionaryError, lock_file_for
from scrubber.handlers import FileResult, handler_for, supported_extensions
from scrubber.report import FileReport, clean, format_report, safe_error, write_report_csv
from scrubber.scrub import Replacement, ReviewItem, TextScrubber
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
    parser.add_argument("--show-originals", action=argparse.BooleanOptionalAction, default=None,
                        help="print full original numbers in the report (masked otherwise); "
                             "--no-show-originals masks them even if settings.ini says yes")
    parser.add_argument("--report", type=Path, help="also write the report to this CSV file")
    parser.add_argument("--quiet", action="store_true", help="print only failures and the summary")
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    """Run the scrubber; return the exit code."""
    args = build_parser().parse_args(argv)
    try:
        settings = _load_settings(args)
        dictionary = _load_dictionary(settings)
        scrubber = TextScrubber(settings, dictionary)
        jobs = collect_jobs(args.inputs, settings)
    except (SettingsError, DictionaryError, UsageError) as exc:
        print(f"error: {clean(exc)}", file=sys.stderr)
        return EXIT_NOTHING_DONE

    if not jobs:
        print("No files to scrub.")
        return EXIT_OK

    try:
        settings.output_folder.mkdir(parents=True, exist_ok=True)
        # Private (0700) folder for everything written during the run,
        # removed in `finally` whatever happens.
        staging = Path(tempfile.mkdtemp(prefix=".scrubbing-", dir=settings.output_folder))
    except OSError as exc:
        print(f"error: can't create the output folder: {safe_error(exc)}", file=sys.stderr)
        return EXIT_NOTHING_DONE
    try:
        if dictionary is not None:
            _discover(jobs, scrubber, staging)
        # Names are scrubbed after discovery, so a number that only became
        # known inside a file is also removed from that file's name.
        scrub_names(jobs, scrubber)
        try:
            check_paths(jobs, settings, args.report)
        except UsageError as exc:
            print(f"error: {clean(exc)}", file=sys.stderr)
            return EXIT_NOTHING_DONE
        output_root = staging / "out"
        reports = [_scrub_one(job, output_root, scrubber) for job in jobs]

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

        _publish(output_root, settings.output_folder)
    finally:
        shutil.rmtree(staging, ignore_errors=True)

    header = (f"Scrubbing {len(jobs)} file{'s' if len(jobs) != 1 else ''} with "
              f"{settings.settings_file.name} "
              + (f"(dictionary: {settings.dictionary})" if dictionary else "(mode: last3)"))
    print(format_report(reports, header=header, output_folder=str(settings.output_folder),
                        show_originals=settings.show_originals, quiet=args.quiet,
                        dictionary_note=dictionary_note))
    if args.report:
        try:
            write_report_csv(args.report, reports, settings.show_originals)
        except OSError as exc:
            # Checked up front, but the folder could vanish during the run.
            # The scrubbed files are already published, so this is exit 1.
            print(f"error: report not written: {safe_error(exc)}", file=sys.stderr)
            return EXIT_SOME_FAILED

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


@dataclass
class Job:
    """One file to scrub.

    source   the original file
    output   where its scrubbed copy goes, relative to the output folder
             (sensitive values are removed from it by scrub_names())
    renamed  Replacements made in the file/folder names (for the report)
    name_review  long numbers left in the names, for the review list
    """

    source: Path
    output: Path
    renamed: List[Replacement] = field(default_factory=list)
    name_review: List[ReviewItem] = field(default_factory=list)


def collect_jobs(inputs: List[Path], settings: Settings) -> List[Job]:
    """List the files to scrub, with their output path before name scrubbing.

    Files given directly keep just their name; files found in a folder keep
    their path inside that folder. scrub_names() later removes sensitive
    values from these paths.
    Raises UsageError for a missing input or an output folder equal to an
    input folder.
    """
    output = settings.output_folder.resolve()
    if output.exists() and not output.is_dir():
        raise UsageError(f"the output folder is an existing file: {settings.output_folder}")
    jobs: List[Job] = []
    for given in inputs:
        path = given.expanduser()
        if not path.exists():
            raise UsageError(f"not found: {given}")
        if path.is_dir():
            if _path_key(path) == _path_key(output):
                raise UsageError("the output folder can't be the folder being scrubbed")
            for source in _walk(path, settings):
                jobs.append(Job(source, source.relative_to(path)))
        elif not _is_excluded(path, settings):
            jobs.append(Job(path, Path(path.name)))
    return jobs


def scrub_names(jobs: List[Job], scrubber: TextScrubber) -> None:
    """Scrub sensitive values out of every job's output path, in place.

    A name holding an SSN or account number ("Bob 234-56-7890.csv") becomes
    "Bob XXX-XX-XXXX.csv", so the output folder and the report never show it.
    Each folder name and the file name (not its extension) is scrubbed.
    """
    used = set()
    for job in jobs:
        scrubber.start_review()
        job.output, job.renamed = _scrubbed_path(job.output, scrubber)
        job.name_review, _ = scrubber.take_review()
        # Two names can become the same once scrubbed ("SSN 123-45-6789.csv"
        # and "SSN 234-56-7890.csv"); number the later ones " (2)", " (3)".
        base, count = job.output, 1
        while _path_key(job.output) in used:
            count += 1
            job.output = base.with_name(f"{base.stem} ({count}){base.suffix}")
        used.add(_path_key(job.output))


def _scrubbed_path(relative: Path, scrubber: TextScrubber):
    """Return (scrubbed relative path, Replacements made in its names)."""
    parts, renamed = [], []
    *folders, filename = relative.parts
    for folder in folders:
        new_folder, records = _scrub_name(folder, "folder name", scrubber)
        parts.append(new_folder)
        renamed.extend(records)
    stem, suffix = Path(filename).stem, Path(filename).suffix
    new_stem, records = _scrub_name(stem, "file name", scrubber)
    parts.append(new_stem + suffix)
    renamed.extend(records)
    return Path(*parts), renamed


def _scrub_name(name: str, location: str, scrubber: TextScrubber):
    """Scrub one file or folder name. Returns (new name, Replacements).

    Names often join words with "_" or "-" ("John_123-45-6789"), which
    would hide a number from the detectors (they need it to stand alone).
    So the search runs on a copy with "_", and any "-" that isn't between two
    digits, read as spaces (same length, so positions match). A dash between
    digits is part of the number ("123-45-6789", "0000-12345") and is kept.
    The replacements go into the real name.
    """
    spaced = _NAME_JOINERS.sub(" ", name)
    planned = scrubber.plan(spaced, location)
    result = name
    for start, end, new_text, _ in reversed(planned):
        result = result[:start] + new_text + result[end:]
    return result, [record for *_, record in planned]


# "_" anywhere, and "-" unless it sits between two digits.
_NAME_JOINERS = re.compile(r"_|(?<!\d)-|-(?!\d)")


def _path_key(path: Path) -> str:
    """A path for comparing: absolute, symlinks resolved, case ignored.

    The usual macOS and Windows file systems ignore case, so "KEEP.csv" and
    "keep.csv" are the same file there. Ignoring case everywhere errs on
    the safe side (at worst it refuses a run that would have been fine).
    """
    return str(Path(path).expanduser().resolve()).casefold()


def check_paths(jobs: List[Job], settings: Settings, report: Optional[Path]) -> None:
    """Refuse to start if any write could land on a file we must not change.

    Protected: every input file, the dictionary, its Excel lock file and its
    backups, and the settings file. Checked: every scrubbed output and the
    --report file. Two outputs with the same name are refused too (the
    second would silently replace the first).
    Messages name the scrubbed output path, never an original file name.
    """
    output = settings.output_folder.resolve()
    protected = {_path_key(job.source) for job in jobs}
    protected |= {_path_key(settings.dictionary), _path_key(lock_file_for(settings.dictionary)),
                  _path_key(settings.settings_file)}

    def is_protected(path: Path) -> bool:
        return _path_key(path) in protected or _is_dictionary_backup(path, settings)

    targets = set()
    for job in jobs:
        target = _path_key(output / job.output)
        if is_protected(output / job.output):
            raise UsageError(f"output {job.output} would overwrite an input file, "
                             f"the dictionary or the settings file")
        if target in targets:
            raise UsageError(f"two inputs would write the same output file: {job.output}")
        targets.add(target)

    if report is not None:
        report = report.expanduser().resolve()
        if is_protected(report) or _path_key(report) in targets:
            raise UsageError("--report would overwrite an input file, an output file, "
                             "the dictionary or the settings file")
        if not report.parent.is_dir() or report.is_dir():
            raise UsageError("--report must be a file in a folder that exists")


def _walk(folder: Path, settings: Settings) -> List[Path]:
    """Every file under folder, sorted, minus excluded ones. Symlinks aren't followed."""
    output = _path_key(settings.output_folder)
    found = []
    for root, dirs, files in os.walk(folder):
        root_path = Path(root)
        # Prune hidden folders and the output folder in place, so os.walk
        # doesn't go into them.
        dirs[:] = sorted(d for d in dirs
                         if not d.startswith(".") and _path_key(root_path / d) != output)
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
    if _path_key(path) == _path_key(settings.dictionary):
        return True
    return _is_dictionary_backup(path, settings)


def _is_dictionary_backup(path: Path, settings: Settings) -> bool:
    """True for <dictionary folder>/<dictionary name>.backup-*, made by dictionary.save()."""
    dictionary = settings.dictionary
    return (_path_key(path.resolve().parent) == _path_key(dictionary.resolve().parent)
            and path.name.casefold().startswith((dictionary.stem + ".backup-").casefold()))


def _scrub_one(job: Job, staging: Path, scrubber: TextScrubber) -> FileReport:
    """Scrub one file into its staging path; never raises.

    The report shows the scrubbed output name, and name changes are listed
    first among the file's replacements.
    """
    name = str(job.output)
    target = staging / job.output
    handler = handler_for(job.source)
    if handler is None:
        return FileReport(name, FileResult(
            replacements=list(job.renamed),
            skipped=f"unsupported file type (supported: {', '.join(supported_extensions())})"))
    target.parent.mkdir(parents=True, exist_ok=True)
    scrubber.start_review()
    try:
        result = handler(job.source, target, scrubber)
    except Exception as exc:  # one bad file must not stop the run
        target.unlink(missing_ok=True)
        return FileReport(name, error=f"{type(exc).__name__}: {exc}")
    review, more = scrubber.take_review()
    if result.skipped:
        target.unlink(missing_ok=True)  # nothing unscrubbed reaches the output
        return FileReport(name, result)
    result.replacements[:0] = job.renamed
    return FileReport(name, result, review=job.name_review + review, review_more=more)


def _discover(jobs: List[Job], scrubber: TextScrubber, staging: Path) -> None:
    """Dictionary mode: read every file once so all account numbers are known.

    Why: a number is replaced anywhere once it is in the dictionary, but a
    NEW number only becomes known where it is first labelled. Without this
    pass, an unlabelled copy that comes earlier (sheet 1, or an earlier
    file) than the labelled one would be missed. This pass gives every new
    number its ID; the real pass then replaces every copy. Outputs and errors
    from this pass are thrown away (the real pass reports them). They are
    written inside the private staging folder, which is always removed.
    """
    folder = staging / "discover"
    folder.mkdir()
    for number, job in enumerate(jobs):
        handler = handler_for(job.source)
        if handler is None:
            continue
        try:
            handler(job.source, folder / f"{number}{job.source.suffix}", scrubber)
        except Exception:  # reported by the real pass
            pass
    scrubber.start_review()  # this pass's review list is thrown away too
    shutil.rmtree(folder, ignore_errors=True)


def _publish(staging: Path, output: Path) -> None:
    """Move every staged file into the output folder, keeping sub-folders."""
    for root, _dirs, files in os.walk(staging):
        for name in files:
            staged = Path(root) / name
            final = output / staged.relative_to(staging)
            final.parent.mkdir(parents=True, exist_ok=True)
            os.replace(staged, final)
