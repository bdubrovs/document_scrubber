"""
One scrub run, shared by the command line (cli.py) and the local page (ui.py).

WHERE IT SITS
    Below the two front ends, above the file handlers. Both front ends call
    run_scrub() and only differ in how they collect input and show results.

DATA FLOW
    1. Load the account dictionary (both modes).
    2. List the files to scrub (folders are searched, sub-folders included).
    3. Scrub file and folder names, then check that no write can land on a
       protected file.
    4. Scrub each file into a hidden staging folder inside the output folder.
       A file that fails is reported; the others carry on.
    5. Only then move the scrubbed files from staging into the output folder.
    6. Return a RunResult: one FileReport per file, where each output went,
       the suspected numbers still readable in those outputs (one entry per
       number, whatever file it is in), and the exit code. The caller prints
       or shows it.

KEY RULES
    * A run only reads the dictionary: only accounts already in it are
      replaced, and it is never changed, backed up or locked (accounts a
      person approves on the page are added by confirm.py, before the run
      that replaces them). SSNs approved there come in as confirmed_ssns and
      are replaced in this run only; nothing saves them. Every other
      number that looks like an account is left readable and listed, and
      likely ones give exit code 3 so a script notices too.
    * Original files are never written to. The run refuses to start if an
      output file or the report file would land on an input file, the
      dictionary (or its lock/backups), the Excel list of suspected accounts
      beside it (cli.py writes it, in full numbers) or the settings file. No
      file named like such a list (*.suspected.xlsx) is ever an input.
    * SSNs and dictionary accounts in file and folder names are scrubbed too, so
      the output folder and the report never show them. A suspected number
      stays in the output's name; reports and error messages mask it.
    * If anything stops the run before step 5, the staging folder is deleted
      and nothing is published. (If moving the files into place fails part-way,
      the error says which file failed; running again is safe.)
    * Work folders (.scrubbing-* in the output folder here, and the page's
      document-scrubber-uploads-* in the system temp folder) hold an .alive
      file refreshed every HEARTBEAT_SECONDS while in use. Each run first
      deletes .scrubbing-* folders whose .alive went stale (a crashed run's
      leftovers, which may hold unscrubbed copies), whatever their age; the
      page cleans its upload folders the same way when it starts.
    * Hidden files, Excel lock files (~$...), the dictionary and its backups,
      and the output folder itself are never scrubbed as inputs.

EXIT CODES (RunResult.exit_code)
    0  every file scrubbed (or skipped with a reason)
    1  at least one file failed; the rest were scrubbed
    2  nothing was done: bad dictionary or bad paths (RunResult.error says
       why). Also returned when moving the scrubbed files into the output
       folder failed part-way; the error names the file that failed.
    3  as 0, but likely account numbers are still readable in the scrubbed
       copies, or numbers labelled or written like an SSN, or with the same
       digits as one the run replaced (suspects.SURE_SSN_REASONS). 9 digits
       with no label and unsure numbers alone don't give 3.
"""

from __future__ import annotations

import os
import shutil
import tempfile
import threading
import time
import unicodedata
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import AbstractSet, List, Optional

from scrubber.detectors import account_key
from scrubber.dictionary import AccountDictionary, DictionaryError, lock_file_for
from scrubber.handlers import FileResult, handler_for, supported_extensions
from scrubber.handlers.pdf_handler import UnreadablePdf
from scrubber.report import FileReport, clean, hide_numbers, safe_error
from scrubber.scrub import Replacement, TextScrubber
from scrubber.settings import Settings, full_path
from scrubber.suspects import (
    NO_ID_REASONS,
    SURE_SSN_REASONS,
    SUSPECTS_SUFFIX,
    Sighting,
    Suspect,
    collect_suspects,
    in_group,
    suspects_path,
)

EXIT_OK, EXIT_SOME_FAILED, EXIT_NOTHING_DONE, EXIT_STILL_READABLE = 0, 1, 2, 3

# Work folders inside the output folder, and how their liveness is kept.
STAGING_PREFIX = ".scrubbing-"
# The page's uploaded copies (ui.py), kept in the system's temp folder.
UPLOAD_PREFIX = "document-scrubber-uploads-"
ALIVE_FILE = ".alive"
HEARTBEAT_SECONDS = 30
# A work folder whose .alive is older than this belongs to no running
# program (it would have been refreshed), so it is a crash leftover.
STALE_SECONDS = 5 * 60


class UsageError(Exception):
    """A problem with the paths given; nothing has been done yet."""


class Heartbeat:
    """Keeps a work folder's .alive file fresh while the folder is in use.

    Writes the file at once, then refreshes it every HEARTBEAT_SECONDS from
    a background thread until stop() is called. remove_leftovers() uses it
    to tell a folder in use (by this or another running copy) from a
    crash leftover.
    """

    def __init__(self, folder: Path):
        self.marker = folder / ALIVE_FILE
        self._stopped = threading.Event()
        self._touch()
        self._thread = threading.Thread(target=self._beat, daemon=True)
        self._thread.start()

    def _touch(self) -> None:
        """Refresh the marker's time (ignored if the folder is gone)."""
        try:
            self.marker.touch()
        except OSError:
            pass

    def _beat(self) -> None:
        """Refresh the marker until stopped."""
        while not self._stopped.wait(HEARTBEAT_SECONDS):
            self._touch()

    def stop(self) -> None:
        """Stop refreshing (the folder is about to be deleted).

        Waits for the background thread to end, so a refresh already under
        way can't touch .alive after stop() returns (and re-create it while
        the folder is being deleted).
        """
        self._stopped.set()
        self._thread.join(timeout=5)


def remove_leftovers(folder: Path, prefix: str = STAGING_PREFIX,
                     now: Optional[float] = None) -> List[Path]:
    """Delete crash leftovers: work folders whose .alive went stale.

    Work folders are .scrubbing-* in the output folder (runs) and
    document-scrubber-uploads-* in the temp folder (the page); `prefix`
    says which to look for in `folder`. A folder in use has a fresh .alive
    (see Heartbeat); one without the file counts from the folder's own
    time. Returns the work folders kept because they are still in use or
    too recent to judge.
    """
    if not folder.is_dir():
        return []
    now = time.time() if now is None else now
    kept = []
    for path in folder.iterdir():
        if not path.name.startswith(prefix):
            continue
        if not path.is_dir() or path.is_symlink():
            continue
        marker = path / ALIVE_FILE
        try:
            stamp = (marker if marker.exists() else path).stat().st_mtime
        except OSError:
            continue
        if now - stamp > STALE_SECONDS:
            shutil.rmtree(path, ignore_errors=True)
        else:
            kept.append(path)
    return kept


@dataclass
class RunResult:
    """What one run did, for the caller to show.

    exit_code        see EXIT CODES above
    error            why nothing was done (exit code 2), else ""
    reports          one FileReport per file, in input order
    outputs          the published output file for each report, or None
                     (failed or skipped files have no output)
    suspects         the suspected numbers still readable in the outputs, one
                     entry per number. Files with no output add nothing.
    """

    exit_code: int
    error: str = ""
    reports: List[FileReport] = field(default_factory=list)
    outputs: List[Optional[Path]] = field(default_factory=list)
    suspects: List[Suspect] = field(default_factory=list)


def run_scrub(inputs: List[Path], settings: Settings, report: Optional[Path] = None,
              confirmed_ssns: AbstractSet[str] = frozenset()) -> RunResult:
    """Scrub the given files and folders with these settings.

    report         a report file the caller will write afterwards; only used
                   to check that it can't overwrite a protected file
    confirmed_ssns 9-digit strings the user approved as SSNs on the page;
                   they are replaced wherever their digits appear, in every
                   layout, before the other rules run. Only in memory; never
                   written to the dictionary file. Pass them again on every
                   further call, or a scrub will write them back into copies.
    Never raises for problems with the inputs, dictionary or paths: they
    come back as RunResult.error with exit code 2. (Ctrl+C still stops it,
    leaving no trace.)
    """
    try:
        scrubber = TextScrubber(settings, AccountDictionary.load(settings.dictionary),
                                confirmed_ssns)
        jobs = collect_jobs(inputs, settings)
    except (DictionaryError, UsageError) as exc:
        return RunResult(EXIT_NOTHING_DONE, error=clean(exc))
    if not jobs:
        return RunResult(EXIT_OK)

    try:
        settings.output_folder.mkdir(parents=True, exist_ok=True)
        remove_leftovers(settings.output_folder)  # an earlier crash's copies
        # Folder for everything written during the run (owner-only on macOS
        # and Linux), removed in `finally` whatever happens.
        staging = Path(tempfile.mkdtemp(prefix=STAGING_PREFIX, dir=settings.output_folder))
    except OSError as exc:
        return RunResult(EXIT_NOTHING_DONE, error=f"can't create the output folder: {safe_error(exc)}")
    heartbeat = Heartbeat(staging)
    try:
        scrub_names(jobs, scrubber)
        try:
            check_paths(jobs, settings, report)
        except UsageError as exc:
            return RunResult(EXIT_NOTHING_DONE, error=_name_error(exc, jobs))
        output_root = staging / "out"
        reports = [_scrub_one(job, output_root, scrubber) for job in jobs]

        try:
            _publish(output_root, settings.output_folder)
        except OSError as exc:
            # For example an earlier output open in Excel on Windows.
            return RunResult(EXIT_NOTHING_DONE,
                             error=f"couldn't put the scrubbed files in the output folder "
                                   f"({_name_error(exc, jobs)}); some may be missing; "
                                   f"running again is safe")
    finally:
        heartbeat.stop()
        shutil.rmtree(staging, ignore_errors=True)

    outputs = [settings.output_folder / job.output if r.copied else None
               for job, r in zip(jobs, reports)]
    # Only files with a scrubbed copy: nothing is readable in a copy that
    # doesn't exist.
    # Every SSN replaced in the run, in names and in texts: a file that failed
    # has no result, but its name was still scrubbed.
    replaced = [x for job in jobs for x in job.renamed]
    replaced += [x for r in reports if r.result for x in r.result.replacements]
    suspects = collect_suspects(((r.name, r.suspects) for r in reports if r.copied),
                                ssns=[x.original for x in replaced if x.kind == "ssn"])
    # Digits that are an account in the dictionary are never offered as an SSN,
    # also not when they stand inside something longer ("234567890-2026"):
    # approving them would replace that known account with the SSN text.
    for s in suspects:
        if s.ssn and scrubber.dictionary.is_known(s.ssn):
            s.ssn = ""
    # IDs for the ones that could be added to the dictionary as they are.
    accounts = [s for s in suspects if s.reason not in NO_ID_REASONS]
    for suspect, new_id in zip(accounts, scrubber.dictionary.next_ids(len(accounts))):
        suspect.suggested_id = new_id
    # A failed file comes first: its text wasn't scrubbed at all.
    if any(r.error is not None for r in reports):
        code = EXIT_SOME_FAILED
    else:
        # What is written or labelled like an SSN is no guess either.
        serious = in_group(suspects, "likely") or any(s.reason in SURE_SSN_REASONS for s in suspects)
        code = EXIT_STILL_READABLE if serious else EXIT_OK
    return RunResult(code, reports=reports, outputs=outputs, suspects=suspects)


@dataclass
class Job:
    """One file to scrub.

    source   the original file
    output   where its scrubbed copy goes, relative to the output folder
             (sensitive values are removed from it by scrub_names())
    renamed  Replacements made in the file/folder names (for the report)
    name_suspects  suspected numbers left in the names
    """

    source: Path
    output: Path
    renamed: List[Replacement] = field(default_factory=list)
    name_suspects: List[Sighting] = field(default_factory=list)


def collect_jobs(inputs: List[Path], settings: Settings) -> List[Job]:
    """List the files to scrub, with their output path before name scrubbing.

    Files given directly keep just their name; files found in a folder keep
    their path inside that folder. scrub_names() later removes sensitive
    values from these paths.
    Raises UsageError for a missing input or an output folder equal to an
    input folder.
    """
    output = full_path(settings.output_folder)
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

    A name holding an SSN or dictionary account ("Bob 234-56-7890.csv") becomes
    "Bob XXX-XX-XXXX.csv", so the output folder and the report never show it.
    Each folder name and the file name (not its extension) is scrubbed.
    """
    used = set()
    for job in jobs:
        scrubber.start_suspects()
        job.output, job.renamed = _scrubbed_path(job.output, scrubber)
        job.name_suspects = scrubber.take_suspects()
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
    """Scrub one file or folder name. Returns (new name, Replacements)."""
    planned = scrubber.plan_name(name, location)
    result = name
    for start, end, new_text, _ in reversed(planned):
        result = result[:start] + new_text + result[end:]
    return result, [record for *_, record in planned]


def _name_error(exc: Exception, jobs: List[Job]) -> str:
    """An error message naming an output, with every number in it hidden.

    Accounts in the dictionary are already replaced in output names. The
    suspected ones are masked by their key, since safe_error only blanks out
    runs of digits and would leave a code such as A1B2C3D4.
    """
    keys = {account_key(s.original) for job in jobs for s in job.name_suspects}
    return safe_error(hide_numbers(clean(exc), keys))


def _path_key(path: Path) -> str:
    """A path for comparing: absolute, symlinks resolved, case ignored.

    The usual macOS and Windows file systems ignore case, so "KEEP.csv" and
    "keep.csv" are the same file there, and macOS treats "é" written as one
    or as two characters as the same name (hence the NFC form). Ignoring
    both everywhere errs on the safe side (at worst it refuses a run that
    would have been fine).
    """
    resolved = str(full_path(path))
    return unicodedata.normalize("NFC", resolved).casefold()


def check_paths(jobs: List[Job], settings: Settings, report: Optional[Path]) -> None:
    """Refuse to start if any write could land on a file we must not change.

    Protected: every input file, the dictionary, its Excel lock file and its
    backups, the list of suspected accounts, and the settings file. Checked:
    every scrubbed output and the --report file. Two outputs with the same name
    are refused too (the second would silently replace the first).
    Messages name the scrubbed output path, never an original file name.
    """
    output = full_path(settings.output_folder)
    protected = {_path_key(job.source) for job in jobs}
    protected |= {_path_key(settings.dictionary), _path_key(lock_file_for(settings.dictionary)),
                  _path_key(suspects_path(settings.dictionary)), _path_key(settings.settings_file)}

    def is_protected(path: Path) -> bool:
        """True if writing to path could change a file we must not change."""
        return _path_key(path) in protected or _is_dictionary_backup(path, settings)

    targets = set()
    for job in jobs:
        target = _path_key(output / job.output)
        if is_protected(output / job.output):
            raise UsageError(f"output {job.output} would overwrite an input file, "
                             f"the dictionary, the list of suspected accounts or the settings file")
        if target in targets:
            raise UsageError(f"two inputs would write the same output file: {job.output}")
        targets.add(target)

    if report is not None:
        report = full_path(report)
        if is_protected(report) or _path_key(report) in targets:
            raise UsageError("--report would overwrite an input file, an output file, "
                             "the dictionary, the list of suspected accounts or the settings file")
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
    """Files that are never inputs.

    Hidden files, Excel lock files, the dictionary, its backups and every list
    of suspected accounts, whichever dictionary it belongs to: each holds full
    numbers of an earlier run.
    """
    name = path.name
    if name.startswith(".") or name.startswith("~$"):
        return True
    if name.casefold().endswith(SUSPECTS_SUFFIX) or _path_key(path) == _path_key(settings.dictionary):
        return True
    return _is_dictionary_backup(path, settings)


def _is_dictionary_backup(path: Path, settings: Settings) -> bool:
    """True for <dictionary folder>/<dictionary name>.backup-*, made by dictionary.save()."""
    dictionary = settings.dictionary
    return (_path_key(path.resolve().parent) == _path_key(dictionary.resolve().parent)
            and path.name.casefold().startswith((dictionary.stem + ".backup-").casefold()))


def _bad_office_file(source: Path) -> str:
    """Say in plain words why a .docx or .xlsx couldn't be unpacked, and what to do.

    Both kinds are zip files inside, so Python only says "File is not a zip
    file", which means nothing to most people. A password-protected file and
    an old .doc/.xls that was renamed aren't zips either, so the message names
    those causes too. If the file itself is a zip, the damage is further in: a
    part of it, or a document embedded in it.
    """
    suffix = source.suffix.lower()
    program, old = ("Word", ".doc") if suffix == ".docx" else ("Excel", ".xls")
    if zipfile.is_zipfile(source):
        return (f"part of this {program} file, or a file embedded in it, is damaged. Open it in "
                f"{program}, remove or replace anything that won't open, save it as a new "
                f"{suffix} file and try again")
    return (f"not a valid {program} file. It may be empty, damaged, password-protected, or "
            f"an older format (such as {old}) renamed to {suffix}. Open it in {program}, "
            f"save it as a new {suffix} file without a password and try again")


def _scrub_one(job: Job, staging: Path, scrubber: TextScrubber) -> FileReport:
    """Scrub one file into its staging path; never raises.

    The report shows the scrubbed output name, and name changes are listed
    first among the file's replacements. The same goes for suspected numbers;
    a file that fails or is skipped has only the ones in its name.
    """
    name = str(job.output)
    target = staging / job.output
    handler = handler_for(job.source)
    if handler is None:
        return FileReport(name, FileResult(
            replacements=list(job.renamed),
            skipped=f"unsupported file type (supported: {', '.join(supported_extensions())})"),
            suspects=job.name_suspects)
    target.parent.mkdir(parents=True, exist_ok=True)
    scrubber.start_suspects()
    try:
        result = handler(job.source, target, scrubber)
    except zipfile.BadZipFile:  # Word and Excel files are zips inside
        target.unlink(missing_ok=True)
        return FileReport(name, error=_bad_office_file(job.source), suspects=job.name_suspects)
    except UnreadablePdf as exc:  # its message is already in plain words
        target.unlink(missing_ok=True)
        return FileReport(name, error=str(exc), suspects=job.name_suspects)
    except Exception as exc:  # one bad file must not stop the run
        target.unlink(missing_ok=True)
        return FileReport(name, error=f"{type(exc).__name__}: {exc}", suspects=job.name_suspects)
    content_suspects = scrubber.take_suspects()
    if result.skipped:
        target.unlink(missing_ok=True)  # nothing unscrubbed reaches the output
        return FileReport(name, result, suspects=job.name_suspects)
    result.replacements[:0] = job.renamed
    return FileReport(name, result, suspects=job.name_suspects + content_suspects)


def _publish(staging: Path, output: Path) -> None:
    """Move every staged file into the output folder, keeping sub-folders."""
    for root, _dirs, files in os.walk(staging):
        for name in files:
            staged = Path(root) / name
            relative = staged.relative_to(staging)
            final = output / relative
            try:
                final.parent.mkdir(parents=True, exist_ok=True)
                os.replace(staged, final)
            except OSError as exc:
                # Name the output (already scrubbed), not the staging path.
                raise OSError(f"can't write {relative}: {exc.strerror or type(exc).__name__}") from None
