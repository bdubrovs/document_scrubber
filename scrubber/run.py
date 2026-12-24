"""
One scrub run, shared by the command line (cli.py) and the local page (ui.py).

WHERE IT SITS
    Below the two front ends, above the file handlers. Both front ends call
    run_scrub() and only differ in how they collect input and show results.

DATA FLOW
    1. Load the account dictionary (dictionary mode only).
    2. List the files to scrub (folders are searched, sub-folders included).
    3. Dictionary mode: a discovery pass reads every file once, so each new
       account number has its ID before any file is written (see _discover).
    4. Scrub file and folder names, then check that no write can land on a
       protected file. Scrub each file into a hidden staging folder inside
       the output folder. A file that fails is reported; the others carry on.
    5. Save new dictionary rows (once, with a backup).
    6. Only then move the scrubbed files from staging into the output folder.
    7. Return a RunResult: one FileReport per file, where each output went,
       the suspected numbers still readable in those outputs (one entry per
       number, whatever file it is in), and the exit code. The caller prints
       or shows it.

KEY RULES
    * Original files are never written to. The run refuses to start if an
      output file or the report file would land on an input file, the
      dictionary (or its lock/backups) or the settings file.
    * SSNs and account numbers in file and folder names are scrubbed too, so
      the output folder and the report never show them. A suspected number
      stays in the output's name; reports mask it, and error messages about
      names have their numbers blanked out (safe_error).
    * Steps 5-6 order matters: scrubbed files reference new dictionary IDs, so
      they are only published once the dictionary holding those IDs is saved.
      If anything fails before that, the staging folder is deleted and the
      dictionary is left untouched: no half-finished state. (If moving the
      files into place fails part-way, the dictionary is already saved; the
      error says so and which file failed, and running again is safe.)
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
    2  nothing was done: bad dictionary, bad paths, or the dictionary could
       not be saved (RunResult.error says why). Also returned when moving
       the scrubbed files into the output folder failed part-way; then the
       dictionary WAS saved and the error names the file that failed.
"""

from __future__ import annotations

import os
import re
import shutil
import tempfile
import threading
import time
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional

from scrubber.dictionary import AccountDictionary, DictionaryError, lock_file_for
from scrubber.handlers import FileResult, handler_for, supported_extensions
from scrubber.report import FileReport, clean, safe_error
from scrubber.scrub import Replacement, TextScrubber
from scrubber.settings import Settings, full_path
from scrubber.suspects import Sighting, Suspect, collect_suspects

EXIT_OK, EXIT_SOME_FAILED, EXIT_NOTHING_DONE = 0, 1, 2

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
    dictionary_used  True in dictionary mode
    dictionary_note  line about new dictionary rows ("" if none)
    suspects         the suspected numbers still readable in the outputs, one
                     entry per number. Files with no output add nothing.
    """

    exit_code: int
    error: str = ""
    reports: List[FileReport] = field(default_factory=list)
    outputs: List[Optional[Path]] = field(default_factory=list)
    dictionary_used: bool = False
    dictionary_note: str = ""
    suspects: List[Suspect] = field(default_factory=list)


def run_scrub(inputs: List[Path], settings: Settings, report: Optional[Path] = None) -> RunResult:
    """Scrub the given files and folders with these settings.

    report  a report file the caller will write afterwards; only used to
            check that it can't overwrite a protected file
    Never raises for problems with the inputs, dictionary or paths: they
    come back as RunResult.error with exit code 2. (Ctrl+C still stops it,
    leaving no trace.)
    """
    try:
        dictionary = load_dictionary(settings)
        scrubber = TextScrubber(settings, dictionary)
        jobs = collect_jobs(inputs, settings)
    except (DictionaryError, UsageError) as exc:
        return RunResult(EXIT_NOTHING_DONE, error=clean(exc))
    if not jobs:
        return RunResult(EXIT_OK, dictionary_used=dictionary is not None)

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
        if dictionary is not None:
            _discover(jobs, scrubber, staging)
        # Names are scrubbed after discovery, so a number that only became
        # known inside a file is also removed from that file's name.
        scrub_names(jobs, scrubber)
        try:
            check_paths(jobs, settings, report)
        except UsageError as exc:
            return RunResult(EXIT_NOTHING_DONE, error=safe_error(exc))
        output_root = staging / "out"
        reports = [_scrub_one(job, output_root, scrubber) for job in jobs]

        dictionary_note = ""
        if dictionary is not None:
            try:
                new_rows = len(dictionary.new_rows)
                backup = dictionary.save(backup=settings.backup_dictionary)
            except (DictionaryError, OSError) as exc:
                return RunResult(EXIT_NOTHING_DONE,
                                 error=f"dictionary not saved, so no scrubbed files were written: "
                                       f"{safe_error(exc)}")
            if new_rows:
                dictionary_note = (f"Dictionary: {new_rows} new row{'s' if new_rows != 1 else ''} "
                                   f"added to {settings.dictionary}")
                if backup:
                    dictionary_note += f" (backup: {backup.name})"

        try:
            _publish(output_root, settings.output_folder)
        except OSError as exc:
            # For example an earlier output open in Excel on Windows. The
            # dictionary is already saved, so say so.
            return RunResult(EXIT_NOTHING_DONE, dictionary_used=dictionary is not None,
                             dictionary_note=dictionary_note,
                             error=f"couldn't put the scrubbed files in the output folder "
                                   f"({safe_error(exc)}); some may be missing. The dictionary "
                                   f"was already updated, so running again is safe")
    finally:
        heartbeat.stop()
        shutil.rmtree(staging, ignore_errors=True)

    outputs = [settings.output_folder / job.output if r.copied else None
               for job, r in zip(jobs, reports)]
    # Only files with a scrubbed copy: nothing is readable in a copy that
    # doesn't exist.
    suspects = collect_suspects((r.name, r.suspects) for r in reports if r.copied)
    code = EXIT_SOME_FAILED if any(r.error for r in reports) else EXIT_OK
    return RunResult(code, reports=reports, outputs=outputs,
                     dictionary_used=dictionary is not None, dictionary_note=dictionary_note,
                     suspects=suspects)


def load_dictionary(settings: Settings) -> Optional[AccountDictionary]:
    """Load the dictionary in dictionary mode; None in last3 mode."""
    if settings.mode != "dictionary":
        return None
    return AccountDictionary.load(settings.dictionary)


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

    A name holding an SSN or account number ("Bob 234-56-7890.csv") becomes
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
    backups, and the settings file. Checked: every scrubbed output and the
    --report file. Two outputs with the same name are refused too (the
    second would silently replace the first).
    Messages name the scrubbed output path, never an original file name.
    """
    output = full_path(settings.output_folder)
    protected = {_path_key(job.source) for job in jobs}
    protected |= {_path_key(settings.dictionary), _path_key(lock_file_for(settings.dictionary)),
                  _path_key(settings.settings_file)}

    def is_protected(path: Path) -> bool:
        """True if writing to path could change a file we must not change."""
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
        report = full_path(report)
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
    except Exception as exc:  # one bad file must not stop the run
        target.unlink(missing_ok=True)
        return FileReport(name, error=f"{type(exc).__name__}: {exc}", suspects=job.name_suspects)
    content_suspects = scrubber.take_suspects()
    if result.skipped:
        target.unlink(missing_ok=True)  # nothing unscrubbed reaches the output
        return FileReport(name, result, suspects=job.name_suspects)
    result.replacements[:0] = job.renamed
    return FileReport(name, result, suspects=job.name_suspects + content_suspects)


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
    scrubber.start_suspects()  # this pass's suspected numbers are thrown away too
    shutil.rmtree(folder, ignore_errors=True)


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
