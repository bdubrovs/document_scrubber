"""
The local page: `python -m scrubber.ui` opens the scrubber in your browser.

WHERE IT SITS
    The second front end (the first is cli.py). It serves one page from
    scrubber/ui_static/ to your own browser, takes the files you choose,
    and hands them to run.run_scrub(), exactly like the command line does.

DATA FLOW
    1. Start a small web server on 127.0.0.1 (this computer only) on a free
       port, make a random secret, and open http://127.0.0.1:<port>/?t=<secret>
       in the default browser.
    2. When you click Scrub, the page starts a new batch (POST /api/clear,
       which answers with a batch ID), sends each chosen file with that ID
       (POST /api/upload), then asks for a run (POST /api/run) with the ID and
       this run's mode and "show originals" choice.
    3. The uploaded COPIES sit in a private folder in the system's temp
       folder (never in the output folder, which people often sync or
       share). run_scrub() scrubs exactly the files of that batch into the
       output folder, then the copies are deleted. Your original files are
       never touched at all.
    4. The page shows a warning above everything else, so it is there on
       every tab. Then come the Overview, with one list of the suspected
       numbers still readable in the copies, and a tab per file with its
       replacements, warnings and failures (numbers in full unless
       "show originals" is unticked). A run of one file has no tabs. Each
       output is offered for download (GET /api/download/<run ID>/<n>).
    5. When the person approves or denies suspected numbers, the page sends
       the files again as a new batch and then its choices (POST
       /api/confirm). Approved accounts are added to the dictionary
       (confirm.py), the files are scrubbed again with every SSN approved so
       far, and the answer has the shape of a run's, plus what was done.
    6. The Settings tab reads every setting as written in the settings file
       (GET /api/settings/edit) and saves changes (POST /api/settings/save),
       checked by settings.save_settings() with the same rules as a run.
       Runs re-read the file, so a saved change applies to the next run.
    7. Ctrl+C in the terminal stops the server, after any run in progress
       has finished and its answer is sent, and removes uploads.
    8. The Dictionary tab lists, adds, removes and undoes entries in the
       account dictionary (POST /api/dictionary/{list,add,remove,undo}).
       add, remove and undo take the busy lock (one at a time), then
       dictionary_lock; list skips the busy lock so it works during a run.

KEY RULES (security)
    * Listens on 127.0.0.1 only; there is no option to listen elsewhere, and
      the port can't be shared with another program.
    * Every request must carry the secret (in the address, or in the
      X-Scrubber-Token header the page's script sends). Compared in constant
      time. Without it: 403.
    * The Host header must be 127.0.0.1:<port> or localhost:<port>, so a
      website can't reach the server through a domain name pointed at this
      computer ("DNS rebinding").
    * Every POST must come from the page itself (its Origin header), so
      other websites can't submit to it.
    * Headers tell the browser to load only the page's own files (nothing
      from the internet), never to show the page inside another site, not to
      guess file types, not to send the address on, and not to cache.
    * Limits: 200 MB a file, 1 GB and 500 files a run; a Content-Length that
      isn't a plain non-negative number is refused. A connection that goes
      quiet for 60 seconds is dropped.
    * Uploaded names are cut to their last part (no folders, so "../x" can't
      escape), hidden and Excel-lock names are refused, Windows-forbidden
      characters and device names (CON, NUL, ...) are made safe, and names
      that would be the same file are numbered.
    * Only one run, upload or settings save at a time; a second gets 409
      "busy", so settings never change in the middle of a run. A batch
      started in another tab makes the first tab's batch stale (409), so
      two tabs can never mix their files.
    * Downloads are limited to the outputs of the latest run, named by that
      run's ID, so a link from an older run (another tab) gets 404 instead
      of another run's file. Files are sent in chunks.
    * A failed upload discards its whole batch at once, so no copies wait
      around for a run that won't come.
    * Request lines are not logged (they carry the secret), and unexpected
      errors are answered with a cleaned message (safe_error() blanks out
      numbers) instead of a traceback.
    * The page shows numbers in FULL unless you untick "show originals", so
      you can recognise them. They travel only between this program and your
      browser, both on this computer; the scrubbed copies are what must hold
      no original. The settings file's show_originals has no say here: it is
      for the command line's report.
    * Unticked, replaced and suspected numbers reach the page masked, and the
      full number they are matched by is never sent. File names, places and
      messages have them masked too (report.shown_text), so a download is
      named by the server, not by the page.
    * Replaced numbers come with a row number (0, 1, 2, ...) that says
      which entries belong in one row of the page's table. Only the same
      number gets the same row, so masked look-alikes (different numbers
      whose visible digits are equal) stay apart.
    * /api/confirm takes positions in the latest list, never numbers, and only
      with that list's run ID: after a newer run they mean other numbers.
    * The files arrive and everything is checked before the dictionary is
      saved, and it is saved before the scrub, whose copies use the new IDs.
    * The latest list and the SSNs approved so far (LastRun) hold full numbers.
      They live in memory only, until the next Scrub or until the page stops.
    * Dictionary numbers are masked by default (show_originals defaults to
      False on list); shown_number applies the same rule as the Scrub tab.
      The answer to an add is always masked.
    * version_of identifies a particular on-disk state of the dictionary; the
      tab echoes it back on each write so any concurrent change is detected
      before saving.
    * dictionary_lock is taken by any Dictionary tab write (under busy) and by
      confirm.py saving accounts; list takes it only briefly without busy, so
      the Dictionary tab stays readable during a scrub run.
    * A new dictionary path is saved only after that file was read and found
      usable (both headers, no bad rows); a refused one changes nothing.
    * app.undo holds the removed account's bytes in process memory only;
      nothing is written to disk until undo is called, and undo is set to
      None on stop so bytes are dropped.
"""

from __future__ import annotations

import argparse
import hmac
import json
import os
import secrets
import shutil
import sys
import tempfile
import threading
import unicodedata
import urllib.parse
import webbrowser
from collections import Counter
from dataclasses import dataclass, field, replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import AbstractSet, Callable, Dict, FrozenSet, List, Optional, Sequence, Tuple

from scrubber.confirm import Added, add_accounts, old_copies, read_choice
from scrubber.dictionary import DictionaryError
from scrubber.detectors import account_key, digits_only
from scrubber.manage import (
    MAX_SEARCH,
    NotAccepted,
    OutOfDate,
    Undo,
    add_account,
    find_entries,
    open_dictionary,
    open_file,
    remove_account,
    undo_removal,
    version_of,
)
from scrubber.handlers import supported_extensions
from scrubber.report import (
    FileReport,
    clean,
    hide_numbers,
    readable_note,
    safe_error,
    shown_number,
    shown_original,
    shown_text,
)
from scrubber.run import (
    EXIT_NOTHING_DONE,
    UPLOAD_PREFIX,
    Heartbeat,
    RunResult,
    remove_leftovers,
    run_scrub,
)
from scrubber.scrub import Replacement
from scrubber.settings import (
    DEFAULT_SETTINGS_FILE,
    Settings,
    SettingsError,
    check_setting_values,
    ensure_settings_file,
    full_path,
    load_settings,
    read_raw_settings,
    save_settings,
    setting_defaults,
)
from scrubber.suspects import GROUPS, REASON_TEXT, Suspect

HOST = "127.0.0.1"
MAX_FILE_BYTES = 200 * 1024 * 1024
MAX_RUN_BYTES = 1024 * 1024 * 1024
MAX_FILES = 500
MAX_JSON_BYTES = 10 * 1024
MAX_CONFIRM_BYTES = 512 * 1024  # /api/confirm: a position, and maybe an ID, for every decided number
MAX_NAME_UNITS = 200          # in UTF-8 bytes and in UTF-16 units (Windows)
PAGE_ROWS = 1000              # suspected numbers sent to the page per group
CHUNK = 1024 * 1024
IDLE_TIMEOUT_SECONDS = 60
SEND_TIMEOUT_SECONDS = 10     # how long stop() waits for an answer being sent
TOKEN_HEADER = "X-Scrubber-Token"

STATIC = Path(__file__).resolve().parent / "ui_static"
# Served files: path -> (file name, content type).
STATIC_FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.css": ("app.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
}

SECURITY_HEADERS = {
    # Only the page's own files; nothing from anywhere else, no plugins,
    # no forms posting elsewhere, never inside a frame.
    "Content-Security-Policy": ("default-src 'none'; script-src 'self'; style-src 'self'; "
                                "img-src 'self'; connect-src 'self'; form-action 'none'; "
                                "frame-ancestors 'none'; base-uri 'none'"),
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Cross-Origin-Opener-Policy": "same-origin",
}

# Characters Windows doesn't allow in file names, replaced with "_".
_BAD_NAME_CHARS = set('<>:"|?*')
# Names Windows reserves for devices, with or without an extension.
# Includes the superscript-digit forms and the console names Windows also
# treats as devices.
_RESERVED_NAMES = {"con", "prn", "aux", "nul", "conin$", "conout$",
                   *(f"com{i}" for i in "123456789\u00b9\u00b2\u00b3"),
                   *(f"lpt{i}" for i in "123456789\u00b9\u00b2\u00b3")}


class Busy(Exception):
    """Another run or upload holds the server, or it is stopping; the request is refused."""


class Refused(Exception):
    """A request that can't be carried out; _dispatch() answers with the message.

    status   the HTTP status to answer with
    message  for the page: cleaned, without a full number
    """

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


@dataclass
class LastRun:
    """The run whose list the page shows, kept for /api/confirm.

    run_id          the ID the page got with the list
    suspects        that list, in the order its positions count
    mode            the run's mode and "show originals": scrubbing again
    show_originals  uses the same
    ssns            every SSN approved since the last plain Scrub, 9 digits each
    """

    run_id: str
    suspects: List[Suspect] = field(repr=False)
    mode: str
    show_originals: bool
    ssns: FrozenSet[str] = field(default=frozenset(), repr=False)


class App:
    """What the server remembers between requests.

    settings_path  the settings file, re-read on every request so edits to
                   it apply without restarting
    port           the port the server listens on (set by make_server)
    token          the secret every request must carry
    """

    def __init__(self, settings_path: Path, port: int = 0):
        self.settings_path = settings_path
        self.port = port
        self.token = secrets.token_urlsafe(32)
        self.busy = threading.Lock()          # one run, upload, clear or dict write at a time
        self.sending = threading.Condition()  # guards unsent
        self.unsent = 0                       # answers of runs, uploads... not sent yet
        self.stopping = False                 # set by stop() (Ctrl+C); refuses new work
        self.batch: Optional[str] = None      # ID of the current set of uploads
        self.uploads: Optional[Path] = None   # folder holding the uploaded copies
        self._heartbeat: Optional[Heartbeat] = None  # keeps that folder marked "in use"
        self.uploaded: List[str] = []         # names stored there, in order
        self.uploaded_bytes = 0
        self.outputs: List[Optional[Path]] = []  # latest run's outputs
        self.run_id: Optional[str] = None     # ID of that run, used in download links
        self.output_folder: Optional[Path] = None
        self.last: Optional[LastRun] = None   # context for the next /api/confirm
        self.dictionary_lock = threading.Lock()       # held while the tab reads/writes the dictionary
        self.undo: Optional[Undo] = None              # the latest remove, for one undo
        self.own_version: Optional[str] = None        # version the tab last saved (backup rule)

    def settings(self) -> Settings:
        """Read the settings file again (raises SettingsError)."""
        return load_settings(self.settings_path)

    @property
    def url(self) -> str:
        """The address to open: this computer, this port, with the secret."""
        return f"http://{HOST}:{self.port}/?t={self.token}"

    def allowed_hosts(self) -> set:
        """Host header values accepted (both names for this computer)."""
        return {f"{HOST}:{self.port}", f"localhost:{self.port}"}

    def allowed_origins(self) -> set:
        """Origin header values accepted on POST (the page itself)."""
        return {f"http://{host}" for host in self.allowed_hosts()}

    def clear_uploads(self) -> None:
        """Delete every uploaded copy and the folder holding them; end the batch."""
        if self._heartbeat is not None:
            self._heartbeat.stop()
            self._heartbeat = None
        if self.uploads is not None:
            shutil.rmtree(self.uploads, ignore_errors=True)
        self.uploads, self.uploaded, self.uploaded_bytes, self.batch = None, [], 0, None

    def new_batch(self) -> str:
        """Throw away any earlier uploads and start a new batch; return its ID."""
        self.clear_uploads()
        self.batch = secrets.token_hex(8)
        return self.batch

    def upload_folder(self) -> Path:
        """The folder for this batch's uploads, created on first use.

        It is in the system's temp folder, not the output folder (which may
        be synced or shared). mkdtemp makes it readable by its owner only on
        macOS and Linux; on Windows the temp folder is inside the user's
        own profile. Its .alive marker (run.Heartbeat) tells other copies
        it is in use.
        """
        if self.uploads is None:
            self.uploads = Path(tempfile.mkdtemp(prefix=UPLOAD_PREFIX))
            self._heartbeat = Heartbeat(self.uploads)
        return self.uploads


def clean_upload_name(raw: str) -> str:
    """A safe file name from what the browser sent, or "" if unusable.

    * Keeps only the last part of any path ("C:\\a\\b.csv" or "../b.csv" ->
      "b.csv") and drops control characters.
    * Uses the composed Unicode form (macOS treats "é" written as one or two
      characters as the same file name).
    * Replaces characters Windows forbids with "_", drops trailing dots and
      spaces, and puts "_" before Windows device names (CON.csv -> _CON.csv).
    * Refuses hidden names, Excel lock files (~$...), "." and "..", and
      names over MAX_NAME_UNITS in UTF-8 bytes or UTF-16 units.
    """
    name = raw.replace("\\", "/").rsplit("/", 1)[-1]
    name = unicodedata.normalize("NFC", "".join(ch for ch in name if ch.isprintable()))
    name = "".join("_" if ch in _BAD_NAME_CHARS else ch for ch in name).strip().rstrip(". ")
    if not name or name.startswith(".") or name.startswith("~$"):
        return ""
    # Windows ignores spaces before the extension: "CON .csv" is CON too.
    if name.split(".", 1)[0].rstrip(" ").casefold() in _RESERVED_NAMES:
        name = "_" + name
    if len(name.encode("utf-8")) > MAX_NAME_UNITS or len(name.encode("utf-16-le")) // 2 > MAX_NAME_UNITS:
        return ""
    return name


def _name_key(name: str) -> str:
    """How file systems compare names: composed Unicode form, case ignored."""
    return unicodedata.normalize("NFC", name).casefold()


def unique_name(name: str, taken: List[str]) -> str:
    """name, or name with " (2)", " (3)" ... if a taken name is the same file."""
    used = {_name_key(t) for t in taken}
    stem, dot, suffix = name.rpartition(".")
    if not dot:
        stem, suffix = name, ""
    candidate, count = name, 1
    while _name_key(candidate) in used:
        count += 1
        candidate = f"{stem} ({count})" + (f".{suffix}" if suffix else "")
    return candidate


def content_disposition(name: str) -> str:
    """The header value that makes a browser save a download as name.

    It names the file twice, as RFC 6266 advises: first in plain ASCII, with
    "_" for every other character, for browsers that read only that form, then
    in full, which other browsers prefer.
    """
    plain = "".join(ch if " " <= ch <= "~" else "_" for ch in name)
    plain = plain.replace("\\", "\\\\").replace('"', '\\"')
    return f"attachment; filename=\"{plain}\"; filename*=UTF-8''{urllib.parse.quote(name)}"


def parse_length(value: Optional[str]) -> Optional[int]:
    """A Content-Length as a non-negative int, or None if missing or malformed."""
    if value is None or not value.isascii() or not value.isdigit():
        return None
    return int(value)


def _all_places(reports: Sequence[FileReport]) -> Dict[str, List[Tuple[str, str]]]:
    """Every (file, location) of every suspected number, by Suspect.key.

    From the reports, since Suspect.places stops after MAX_PLACES. Like the
    run's own list, only files with a scrubbed copy count.
    """
    places: Dict[str, List[Tuple[str, str]]] = {}
    for report in reports:
        if report.copied:
            for sighting in report.suspects:
                places.setdefault(account_key(sighting.original), []).append((report.name, sighting.location))
    return places


def _suspect_json(suspect: Suspect, places: Sequence[Tuple[str, str]], pick: int, twin: bool,
                  show_originals: bool, shown: Callable[[str], str]) -> Dict:
    """One suspected number for the page: in full or masked, why it is listed, and where.

    places every (file, location) it is at
    pick   its position in the run's list, which /api/confirm takes
    twin   True when another row looks the same (number and first place)
    shown  what report.shown_text() gave for this run
    """
    return {"number": shown_number(suspect.number, show_originals),
            "why": REASON_TEXT[suspect.reason],
            "places": [{"file": shown(name), "where": shown(location)} for name, location in places],
            "pick": pick,
            "group": suspect.group,
            "account": suspect.can_be_account,
            "ssn": bool(suspect.ssn),
            "twin": twin}


def _row_numbers(records: Sequence[Replacement], show_originals: bool) -> List[int]:
    """Return one int per record: same int means same row on the page's table.

    Two different numbers can look identical once masked (e.g. two SSNs that
    share their last four digits show as the same "***-**-XXXX"). The page
    can't group by what it shows, so the server does it here using the full
    number. The key is never sent to the page; only the resulting int is.

    The int counts from 0 in order of first appearance in this file.
    """
    rows: Dict[tuple, int] = {}
    result = []
    for record in records:
        # One number can be written in several ways. An SSN stored as a number
        # has lost its leading zeros (12345678 is 012-34-5678), so put them
        # back; account_key() is how accounts are compared everywhere.
        if record.kind == "ssn":
            number = digits_only(record.original).zfill(9)
        else:
            number = account_key(record.original)
        key = (record.kind, number, shown_original(record, show_originals), clean(record.replacement))
        result.append(rows.setdefault(key, len(rows)))
    return result


def result_json(result: RunResult, show_originals: bool, output_folder: Path,
                run_id: Optional[str] = None,
                confirmed: Optional[Dict] = None,
                denied: AbstractSet[str] = frozenset()) -> Dict:
    """A run's results in the shape the page shows them (all text cleaned).

    "suspects" has every undecided group, each with its total and at most
    PAGE_ROWS items; the page says how many more there are. Numbers whose
    key is in denied are in "denied" instead: all of them, since the page
    sends the complete set back.
    confirmed  what /api/confirm did, None after a plain run
    denied     Suspect.key of every denied number

    "row" in each replacement entry is an int assigned by _row_numbers():
    entries with the same int belong in one row of the page's table.

    "readable" is how many different suspected numbers are still readable in
    the file's scrubbed copy or its name, without the denied ones. Failed
    and skipped files have no copy, so theirs is 0.
    """
    shown = shown_text(result.reports, show_originals)
    files = []
    for index, report in enumerate(result.reports):
        entry = {"name": shown(report.name), "status": "ok", "message": "",
                 "replacements": [], "warnings": [], "download": None, "readable": 0}
        if report.error is not None:
            entry.update(status="failed", message=shown(safe_error(report.error)))
        elif report.result.skipped:
            entry.update(status="skipped", message=shown(report.result.skipped))
        else:
            # Assign a row number to each replacement so the page can group
            # repeated replacements of the same number into one table row.
            rows = _row_numbers(report.result.replacements, show_originals)
            entry["replacements"] = [
                {"location": shown(r.location), "kind": r.kind,
                 "original": shown_original(r, show_originals),
                 "replacement": clean(r.replacement), "row": row}
                for r, row in zip(report.result.replacements, rows)]
            entry["warnings"] = [shown(w) for w in report.result.warnings]
            if result.outputs[index] is not None:
                entry["download"] = index
            # A number that is in the file more than once counts once, as it
            # does in the run-wide list, which is made from these same ones.
            # Denied ones don't count, as they don't in the page's warning.
            entry["readable"] = len({account_key(s.original) for s in report.suspects} - denied)
        files.append(entry)

    # Two rows that look the same are marked, since their number and place
    # don't tell them apart. Compared as shown: masking can make them alike.
    def looks(suspect: Suspect) -> Tuple[str, Tuple[str, ...]]:
        """What a row shows before it is opened."""
        return (shown_number(suspect.number, False),
                tuple(shown(text) for text in suspect.places[0]) if suspect.places else ())

    rows = Counter(looks(s) for s in result.suspects) if not show_originals else Counter()
    places = _all_places(result.reports)
    items = [(s, _suspect_json(s, places[s.key], pick, rows[looks(s)] > 1, show_originals, shown))
             for pick, s in enumerate(result.suspects)]
    open_items = [(s, item) for s, item in items if s.key not in denied]
    suspects = {}
    for group in GROUPS:
        members = [item for s, item in open_items if s.group == group]
        suspects[group] = {"total": len(members), "items": members[:PAGE_ROWS]}
    return {"exit_code": result.exit_code, "error": result.error, "files": files,
            "readable_note": readable_note([s for s, _ in open_items]), "suspects": suspects,
            "denied": [item for s, item in items if s.key in denied],
            "output_folder": clean(str(output_folder)), "show_originals": show_originals,
            "run": run_id, "confirmed": confirmed}


class Handler(BaseHTTPRequestHandler):
    """Answers the page's requests. self.server.app holds the shared state."""

    server_version = "scrubber"
    sys_version = ""
    timeout = IDLE_TIMEOUT_SECONDS  # drop connections that go quiet

    @property
    def app(self) -> App:
        """The shared state of this server."""
        return self.server.app

    # ------------------------------------------------------------- output
    def log_message(self, format, *args):  # noqa: A002 (name set by the base class)
        """Log nothing: request lines carry the secret and file names."""

    def _send(self, status: int, body: bytes, content_type: str, extra: Optional[Dict] = None):
        """Send one complete response with the security headers."""
        self._responded = True
        self.send_response(status)
        for name, value in {**SECURITY_HEADERS, **(extra or {})}.items():
            self.send_header(name, value)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status: int, data: Dict):
        """Send data as a JSON response."""
        self._send(status, json.dumps(data).encode("utf-8"), "application/json; charset=utf-8")

    def _error(self, status: int, message: str):
        """Send {"error": message} with the given status."""
        self._json(status, {"error": message})

    def _dispatch(self, route: Callable[[], None]):
        """Run one route; turn any unexpected error into a cleaned 500.

        The raw exception is never printed or sent: it may quote a file name
        or path that holds a sensitive number.
        """
        self._responded = False
        try:
            route()
        except Busy as exc:
            self._error(409, str(exc))
        except Refused as exc:
            self._error(exc.status, exc.message)
        except Exception as exc:  # noqa: BLE001 (last line of defence)
            if not self._responded:
                self._error(500, f"unexpected error: {safe_error(f'{type(exc).__name__}: {exc}')}")

    # ------------------------------------------------------------- checks
    def _allowed(self, post: bool) -> bool:
        """Host, secret and (for POST) origin checks. Sends 403 when refused."""
        parsed = urllib.parse.urlsplit(self.path)
        if self.headers.get("Host", "") not in self.app.allowed_hosts():
            self._error(403, "refused: wrong address")
            return False
        given = self.headers.get(TOKEN_HEADER) or urllib.parse.parse_qs(parsed.query).get("t", [""])[0]
        if not hmac.compare_digest(given.encode(), self.app.token.encode()):
            self._error(403, "refused: missing or wrong secret; use the address printed at startup")
            return False
        if post and self.headers.get("Origin", "") not in self.app.allowed_origins():
            self._error(403, "refused: request did not come from the scrubber page")
            return False
        return True

    def _lock(self):
        """Take the busy lock for a request that changes state, or raise Busy."""
        if not self.app.busy.acquire(blocking=False):
            raise Busy("busy: a run is in progress")
        if self.app.stopping:
            self.app.busy.release()
            raise Busy("the scrubber page is stopping")

    def _locked(self, work: Callable[[], Tuple[int, Dict]]):
        """Run work() under the busy lock, then send the (status, data) it returns.

        The answer goes out after the lock is free: the page may send its next
        request at once, and that must not be refused as "busy".
        """
        self._lock()
        try:
            with self.app.sending:
                self.app.unsent += 1  # before the lock is free, so stop() sees it
            try:
                status, data = work()
            finally:
                self.app.busy.release()
            self._json(status, data)
        finally:
            with self.app.sending:
                self.app.unsent -= 1
                self.app.sending.notify_all()

    def _check_batch(self, given: Optional[str]):
        """Raise Busy unless given is the current batch (another tab may have
        started a new one, which makes this tab's batch stale)."""
        if not given or given != self.app.batch:
            raise Busy("these files belong to an older batch (the page may be open in "
                       "another tab); click Scrub again")

    # ------------------------------------------------------------- routes
    def do_GET(self):  # noqa: N802 (name set by the base class)
        """Page files, settings and downloads (after the security checks)."""
        if not self._allowed(post=False):
            return
        path = urllib.parse.urlsplit(self.path).path
        if path in STATIC_FILES:
            return self._dispatch(lambda: self._static(path))
        if path == "/api/settings":
            return self._dispatch(self._settings)
        if path == "/api/settings/edit":
            return self._dispatch(self._settings_edit)
        if path.startswith("/api/download/"):
            return self._dispatch(lambda: self._download(path[len("/api/download/"):]))
        self._error(404, "not found")

    def do_POST(self):  # noqa: N802
        """Batch, upload, run and settings save (after the security checks)."""
        if not self._allowed(post=True):
            return
        if self.headers.get("Transfer-Encoding"):
            return self._error(411, "send a Content-Length")
        path = urllib.parse.urlsplit(self.path).path
        routes = {"/api/clear": self._clear, "/api/upload": self._upload,
                  "/api/run": self._run, "/api/confirm": self._confirm,
                  "/api/settings/save": self._settings_save,
                  "/api/dictionary/list": self._dictionary_list,
                  "/api/dictionary/add": self._dictionary_add,
                  "/api/dictionary/remove": self._dictionary_remove,
                  "/api/dictionary/undo": self._dictionary_undo}
        if path not in routes:
            return self._error(404, "not found")
        self._dispatch(routes[path])

    def _static(self, path: str):
        """Serve one page file, with the secret filled in where it links."""
        name, content_type = STATIC_FILES[path]
        body = (STATIC / name).read_text(encoding="utf-8")
        body = body.replace("{{TOKEN}}", self.app.token)
        self._send(200, body.encode("utf-8"), content_type)

    def _settings(self):
        """The settings the page shows (paths, mode, limits)."""
        try:
            s = self.app.settings()
        except SettingsError as exc:
            return self._error(500, f"settings problem: {clean(exc)}")
        self._json(200, {
            "settings_file": clean(str(s.settings_file)), "dictionary": clean(str(s.dictionary)),
            "output_folder": clean(str(s.output_folder)), "mode": s.mode,
            "review_numbers": s.review_numbers,
            "supported": supported_extensions(),
            "limits": {"file_bytes": MAX_FILE_BYTES, "run_bytes": MAX_RUN_BYTES, "files": MAX_FILES}})

    def _settings_edit(self):
        """Every setting as written in the file, for the Settings tab.

        Values are not checked here, so a file with a bad value still loads
        and can be fixed on the page; "problems" names the bad ones.
        """
        try:
            values = read_raw_settings(self.app.settings_path)
        except SettingsError as exc:
            return self._error(500, f"settings problem: {clean(exc)}")
        problems = check_setting_values(values)
        if not problems:
            try:
                self.app.settings()
            except SettingsError as exc:
                problems = {"": clean(exc)}
        self._json(200, {"settings_file": clean(str(full_path(self.app.settings_path))),
                         "values": values, "defaults": setting_defaults(),
                         "problems": {k: clean(v) for k, v in problems.items()}})

    def _settings_save(self):
        """Save changed settings. Body: {"values": {section: {key: text}}}.

        Refused while a run is in progress. Each bad value is reported in
        "problems" ({"section.key": reason}) and nothing is written then.
        """
        data = self._read_json()
        if data is None:
            return
        values = data.get("values")
        problems = check_setting_values(values)
        if problems:
            return self._json(400, {"error": "some settings need fixing; nothing was saved",
                                    "problems": {k: clean(v) for k, v in problems.items()}})
        self._locked(lambda: self._save(values))

    def _save(self, values: Dict) -> Tuple[int, Dict]:
        """Save checked values (lock held); return the answer.

        A new dictionary path is saved only if the file there can be used.
        The answer then has "accounts", how many it lists.
        """
        app = self.app
        try:
            accounts = self._check_new_dictionary(values)
            changed = save_settings(app.settings_path, values)
        except DictionaryError as exc:
            return 400, {"error": "some settings need fixing; nothing was saved",
                         "problems": {"paths.dictionary": f"can't be used: {clean(exc)}"}}
        except SettingsError as exc:
            return 400, {"error": f"not saved: {clean(exc)}"}
        if accounts is None:
            return 200, {"changed": changed}
        app.undo = None  # it belongs to the dictionary used until now
        return 200, {"changed": changed, "accounts": accounts}

    def _check_new_dictionary(self, values: Dict) -> Optional[int]:
        """How many accounts the newly chosen dictionary lists; None if the
        path doesn't change.

        Raises DictionaryError if the file is missing, lacks a header, has bad
        rows or is open in Excel. A path that stays the same isn't checked, so
        the other settings can be saved while the dictionary has a problem.
        """
        path = self.app.settings_path
        chosen = values.get("paths", {}).get("dictionary")
        if chosen is None or chosen.strip() == read_raw_settings(path)["paths"]["dictionary"]:
            return None
        # Relative paths start from the settings file's folder, as in a run.
        # Joining an absolute path gives just that path.
        file = full_path(full_path(path).parent / Path(chosen.strip()).expanduser())
        with self.app.dictionary_lock:
            return len(open_file(file).entries())

    def _read_json(self, limit: int = MAX_JSON_BYTES) -> Optional[Dict]:
        """The request's JSON object body up to limit bytes, or None after sending an error."""
        length = parse_length(self.headers.get("Content-Length", "0"))
        if length is None:
            self._error(411, "send a valid Content-Length")
            return None
        if length > limit:
            self._error(413, "request too large")
            return None
        try:
            data = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            self._error(400, "bad request")
            return None
        if not isinstance(data, dict):
            self._error(400, "bad request")
            return None
        return data

    def _clear(self):
        """Start a new batch (throwing away earlier uploads); return its ID."""
        self._locked(lambda: (200, {"batch": self.app.new_batch()}))

    def _upload(self):
        """Store one uploaded file (raw body) in the current batch.

        Query: name=<file name>&batch=<ID from /api/clear>. Checks the
        length and limits before reading and writes in chunks. If the file
        is refused (name, size, count) or anything goes wrong while writing,
        the whole batch is discarded (its copies deleted), since it can no
        longer be run as chosen. A stale batch ID (409) leaves the current
        batch alone: it belongs to another tab.
        """
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
        name = clean_upload_name(query.get("name", [""])[0])
        length = parse_length(self.headers.get("Content-Length"))
        if length is None:
            return self._error(411, "send a valid Content-Length")
        self._locked(lambda: self._store(name, length, query.get("batch", [""])[0]))

    def _store(self, name: str, length: int, batch: str) -> Tuple[int, Dict]:
        """Check and write one upload (lock held); return the answer."""
        app = self.app
        self._check_batch(batch)
        refusal = None
        if not name:
            refusal = (400, "file name not allowed (empty, hidden, a lock file or too long)")
        elif length > MAX_FILE_BYTES:
            refusal = (413, "file too large (limit 200 MB)")
        elif len(app.uploaded) >= MAX_FILES:
            refusal = (413, f"too many files (limit {MAX_FILES})")
        elif app.uploaded_bytes + length > MAX_RUN_BYTES:
            refusal = (413, "files too large in total (limit 1 GB)")
        if refusal:
            app.clear_uploads()  # this batch can't be run as chosen: drop its copies
            status, message = refusal
            return status, {"error": f"{message}; nothing was kept, so fix that and click Scrub again"}
        try:
            app.settings()  # refuse uploads while the settings are broken
            folder = app.upload_folder()
        except (SettingsError, OSError) as exc:
            return 500, {"error": f"can't store the file: {safe_error(exc)}"}
        stored = unique_name(name, app.uploaded)
        target = folder / stored
        try:
            remaining = length
            with open(target, "xb") as handle:  # "x": never replace a file
                while remaining:
                    chunk = self.rfile.read(min(CHUNK, remaining))
                    if not chunk:
                        break
                    handle.write(chunk)
                    remaining -= len(chunk)
        except BaseException:
            app.clear_uploads()  # the batch can't be run now: drop all its copies
            raise
        if remaining:
            app.clear_uploads()
            return 400, {"error": "upload ended early; click Scrub again"}
        app.uploaded.append(stored)
        app.uploaded_bytes += length
        return 200, {"name": stored, "size": length}

    def _run(self):
        """Scrub the current batch with this run's options; return the results.

        Body: {"batch": ID, "mode": "dictionary"|"last3", "show_originals":
        true|false}. Without show_originals, numbers are shown in full,
        whatever the settings file says. Exactly the batch's uploaded files
        are scrubbed, and the copies are deleted afterwards whatever happens.
        """
        options = self._read_json()
        if options is None:
            return
        mode = options.get("mode")
        show = options.get("show_originals", True)
        if mode not in (None, "dictionary", "last3") or not isinstance(show, bool):
            return self._error(400, "bad options")
        self._locked(lambda: self._scrub_batch(options.get("batch"), mode, show))

    def _scrub_batch(self, batch: Optional[str], mode: Optional[str], show: bool) -> Tuple[int, Dict]:
        """Scrub the batch with checked options (lock held); return the answer."""
        app = self.app
        self._check_batch(batch)
        try:
            settings = app.settings()
        except SettingsError as exc:
            return 500, {"error": f"settings problem: {clean(exc)}"}
        if mode is not None:
            settings = replace(settings, mode=mode)
        try:
            result = run_scrub(self._batch_files(), settings)
        finally:
            app.clear_uploads()  # the copies are never kept
        return 200, self._finish(result, settings, show)

    def _batch_files(self) -> List[Path]:
        """The current batch's files; raises Refused if there are none or they are gone."""
        app = self.app
        if not app.uploaded:
            raise Refused(400, "no files uploaded")
        files = [app.uploads / name for name in app.uploaded]
        if not all(f.is_file() for f in files):
            raise Refused(409, "the uploaded files are gone (another copy of the page "
                               "may have removed them); click Scrub again")
        return files

    def _finish(self, result: RunResult, settings: Settings, show: bool,
                ssns: FrozenSet[str] = frozenset(), denied: FrozenSet[str] = frozenset(),
                confirmed: Optional[Dict] = None) -> Dict:
        """Remember this run as the latest one; return the page's answer (lock held).

        show       whether the page shows this run's numbers in full
        ssns       every SSN approved so far; a plain run starts with none
        denied     Suspect.key of every denied number
        confirmed  what /api/confirm did, None for a plain run
        """
        app = self.app
        nothing_done = result.exit_code == EXIT_NOTHING_DONE
        app.outputs = [] if nothing_done else result.outputs
        app.output_folder = settings.output_folder
        app.run_id = secrets.token_hex(8)
        app.last = None if nothing_done else LastRun(
            app.run_id, result.suspects, settings.mode, show, ssns)
        return result_json(result, show, settings.output_folder, app.run_id, confirmed, denied)

    def _confirm(self):
        """Carry out what was approved and denied, and scrub the files again.

        Body: {"batch": ID, "run": run ID, "accounts": [positions], "ssns":
        [positions], "denied": [positions], "ids": [texts]}. "ids" holds the ID
        typed for each of "accounts", "" for the next ACCT ID; it may be left
        out. "denied" is the complete set, so taking a denial back works too.
        Mode and "show originals" are those of the run whose list the page shows.
        """
        options = self._read_json(MAX_CONFIRM_BYTES)
        if options is None:
            return
        self._locked(lambda: self._confirm_batch(options))

    def _confirm_batch(self, options: Dict) -> Tuple[int, Dict]:
        """Check, add the accounts, scrub again (lock held); return the answer.

        Whatever is refused leaves the list, its run ID and the earlier
        copies as they were, so the same click works once the cause is gone.
        """
        app = self.app
        batch = options.get("batch")
        # Outside the try: a stale batch ID must not clear another tab's files.
        self._check_batch(batch if isinstance(batch, str) else None)
        try:
            last, run = app.last, options.get("run")
            if last is None or run != last.run_id:
                raise Refused(409, "this list is out of date (another scrub has finished since); "
                                   "nothing was added. Scrub the files again")
            try:
                choice = read_choice(last.suspects, options.get("accounts"), options.get("ssns"),
                                     options.get("denied"), options.get("ids"))
                settings = replace(app.settings(), mode=last.mode)
            except ValueError as exc:
                raise Refused(400, str(exc)) from None
            except SettingsError as exc:
                raise Refused(500, f"settings problem: {clean(exc)}") from None
            files = self._batch_files()
            # The earlier SSNs too, or this scrub writes them back into the copies.
            ssns = last.ssns | choice.ssns
            # Everything is checked and the files are here: only now save.
            # dictionary_lock keeps the tab's list read consistent with this save.
            try:
                with app.dictionary_lock:
                    added = (add_accounts(choice.accounts, settings, choice.own_ids, ssns)
                             if choice.accounts else Added([], None))
            except NotAccepted as exc:  # an ID that can't be used; holds no number
                raise Refused(400, clean(exc)) from None
            except DictionaryError as exc:
                raise Refused(400, safe_error(exc)) from None
            backup = clean(added.backup.name) if added.backup else None
            # Name the backup in an error too: repeating the click saves
            # nothing new, so the next answer can't name it any more.
            saved = "" if not added.ids else (
                "the accounts are in the dictionary" + (f" (backup: {backup})" if backup else "") + ", but ")
            try:
                result = run_scrub(files, settings, confirmed_ssns=ssns)
            except Exception as exc:  # noqa: BLE001 (say that the accounts were saved)
                raise Refused(500, f"{saved}scrubbing again failed: "
                                   f"{safe_error(f'{type(exc).__name__}: {exc}')}") from None
            if result.exit_code == EXIT_NOTHING_DONE:
                raise Refused(409, f"{saved}the files were not scrubbed again: {result.error}")
            # Names of earlier copies can hold numbers of the old list as well
            # as of the new one.
            keys = set() if last.show_originals else {s.key for s in last.suspects + result.suspects}
            confirmed = {
                "accounts": [{"number": shown_number(number, last.show_originals), "id": new_id}
                             for number, new_id in added.ids],
                "ssns": len(choice.ssns),
                "backup": backup,
                "old_copies": [clean(hide_numbers(path.name, keys))
                               for path in old_copies(app.outputs, result.outputs)]}
            return 200, self._finish(result, settings, last.show_originals, ssns, choice.denied, confirmed)
        finally:
            app.clear_uploads()  # the copies are never kept

    def _download(self, rest: str):
        """Send an output of the latest run, as an attachment.

        rest is "<run ID>/<n>"; a link from an older run gets 404. With check=1
        in the address, only says whether the file is there.
        """
        app = self.app
        run_id, _, which = rest.partition("/")
        if app.run_id is None or not hmac.compare_digest(run_id.encode(), app.run_id.encode()):
            return self._error(404, "not found (these results were replaced by a newer run)")
        if not (which.isascii() and which.isdigit()) or int(which) >= len(app.outputs) \
                or app.outputs[int(which)] is None:
            return self._error(404, "not found")
        path = app.outputs[int(which)]
        # Only files inside the output folder, and only if still there.
        root = full_path(app.output_folder)
        resolved = path.resolve()
        if root not in resolved.parents or not resolved.is_file():
            return self._error(404, "the file is no longer in the output folder")
        # The page asks first (check=1), so an error never replaces its results.
        if "check" in urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query):
            return self._json(200, {"ready": True})
        with open(resolved, "rb") as handle:
            size = os.fstat(handle.fileno()).st_size
            self._responded = True
            self.send_response(200)
            headers = {**SECURITY_HEADERS, "Content-Type": "application/octet-stream",
                       "Content-Length": str(size),
                       "Content-Disposition": content_disposition(path.name)}
            for name, value in headers.items():
                self.send_header(name, value)
            self.end_headers()
            shutil.copyfileobj(handle, self.wfile, CHUNK)

    # ------------------------------------------------------------- dictionary tab
    def _dictionary_list(self):
        """List and search the account dictionary without taking the busy lock.

        Body: {"search": str, "show_originals": bool}. The search is applied
        server-side so a full number never needs to be in the URL or the reply.
        Numbers are masked by default. The answer is sent after releasing
        dictionary_lock so the lock is not held during a potentially slow write.
        """
        data = self._read_json()
        if data is None:
            return
        search = data.get("search", "")
        show = data.get("show_originals", False)
        if not isinstance(search, str):
            return self._error(400, "bad options")
        if len(search) > MAX_SEARCH:
            return self._error(400, "bad options")
        if not isinstance(show, bool):
            return self._error(400, "bad options")

        def work(settings: Settings) -> Dict:
            """Read the dictionary and build the answer."""
            dictionary = open_dictionary(settings)
            matched = find_entries(dictionary, search)
            return {
                "dictionary": clean(str(dictionary.path)),
                "version": version_of(dictionary.path, dictionary.stamp),
                "next_id": dictionary.next_ids(1)[0],
                "total": len(dictionary.entries()),
                "found": len(matched),
                "show_originals": show,
                "entries": [
                    {"row": entry.row,
                     "number": shown_number(entry.number, show),
                     "id": clean(entry.account_id)}
                    for entry in matched[:PAGE_ROWS]
                ],
            }

        # _with_dictionary has let go of the lock by the time it returns or
        # raises, so every answer, errors included, is sent without it.
        status, response = self._with_dictionary(work)
        self._json(status, response)

    def _dictionary_add(self):
        """Add an account number to the dictionary (busy lock required).

        Body: {"version": str, "number": str, "id": str}. An empty or missing
        id gives the next ACCT ID. The number in the answer is always masked:
        the page puts it in a message that stays on screen.
        """
        data = self._read_json()
        if data is None:
            return
        version = data.get("version")
        typed = data.get("number")
        app = self.app

        def work(settings: Settings) -> Dict:
            """Add the account; return the response dict."""
            # Back up only when this is the first change since someone else
            # (another run, an Excel edit, another browser tab) last saved.
            backup = settings.backup_dictionary and version != app.own_version
            result = add_account(
                settings, version, typed,
                app.last.ssns if app.last else frozenset(),
                backup, data.get("id"),
            )
            self._remember_version(settings, result.version)
            app.undo = None
            return {
                "number": shown_number(result.number, False),
                "id": clean(result.account_id),
                "note": result.note,
                "backup": clean(result.backup.name) if result.backup else None,
            }

        self._locked(lambda: self._with_dictionary(work))

    def _dictionary_remove(self):
        """Remove an account row from the dictionary (busy lock required).

        Body: {"version": str, "row": int}. Answers with an undo token so the
        operation can be reversed once.
        """
        data = self._read_json()
        if data is None:
            return
        version = data.get("version")
        row = data.get("row")
        app = self.app

        def work(settings: Settings) -> Dict:
            """Remove the account row; set app.undo; return the response dict."""
            backup = settings.backup_dictionary and version != app.own_version
            result = remove_account(settings, version, row, backup)
            self._remember_version(settings, result.version)
            app.undo = result.undo
            return {
                "id": clean(result.account_id),
                "backup": clean(result.backup.name) if result.backup else None,
                "undo": result.undo.token,
            }

        self._locked(lambda: self._with_dictionary(work))

    def _dictionary_undo(self):
        """Put a removed account back (busy lock required).

        Body: {"undo": token}. The token must match app.undo exactly, checked
        with hmac.compare_digest. A failed undo keeps app.undo so it can be
        tried again (e.g. after closing Excel).
        """
        data = self._read_json()
        if data is None:
            return
        app = self.app

        def work(settings: Settings) -> Dict:
            """Check the token, restore the file, clear app.undo."""
            # Token check: out-of-date responses (409) for both missing and wrong token.
            if app.undo is None:
                raise OutOfDate(
                    "this can't be undone any more; use the backup of the dictionary"
                )
            token = data.get("undo")
            if not isinstance(token, str) or not hmac.compare_digest(
                token.encode("utf-8", "backslashreplace"), app.undo.token.encode()
            ):
                raise OutOfDate(
                    "this can't be undone any more; use the backup of the dictionary"
                )
            undo = app.undo
            # undo_removal may raise OutOfDate (file changed) or DictionaryError (I/O).
            # On any error, app.undo is NOT cleared so the person can retry.
            new_version = undo_removal(undo, settings)
            self._remember_version(settings, new_version)
            app.undo = None
            return {"id": clean(undo.account_id)}

        self._locked(lambda: self._with_dictionary(work))

    def _remember_version(self, settings: Settings, version: str) -> None:
        """Note the version the tab just saved, so the next change needs no
        new backup. With backups off nothing is noted: if they are turned on
        later, the next change must make one.
        """
        self.app.own_version = version if settings.backup_dictionary else None

    def _with_dictionary(self, work: Callable[[Settings], Dict]) -> Tuple[int, Dict]:
        """Read settings, then run work(settings) under dictionary_lock.

        Changes come here with the busy lock already held; the list comes
        without it. The order is always busy, then dictionary_lock, so the two
        can't block each other. OutOfDate → 409; NotAccepted or
        DictionaryError → 400 with clean(exc), not safe_error (these messages
        may contain row numbers from 1000 up which safe_error would blank).
        SettingsError → 500.
        """
        app = self.app
        try:
            settings = app.settings()
        except SettingsError as exc:
            raise Refused(500, f"settings problem: {clean(exc)}") from None
        try:
            with app.dictionary_lock:
                return 200, work(settings)
        except OutOfDate as exc:
            raise Refused(409, clean(exc)) from None
        except (NotAccepted, DictionaryError) as exc:
            raise Refused(400, clean(exc)) from None


class LocalServer(ThreadingHTTPServer):
    """The web server: one thread per request, port not shareable.

    allow_reuse_address is off: on Windows it would let another program
    bind the same port and receive the page's requests.
    """

    allow_reuse_address = False
    daemon_threads = True

    def handle_error(self, request, client_address):
        """Note a broken request without printing its details (they may
        include the secret or a file name)."""
        print("scrubber page: a request failed (details hidden)", file=sys.stderr)


def make_server(settings_path: Path, port: int = 0) -> LocalServer:
    """Create (not start) the server on 127.0.0.1. server.app holds the state."""
    app = App(settings_path)
    server = LocalServer((HOST, port), Handler)
    app.port = server.server_address[1]
    server.app = app
    return server


def stop(server: LocalServer) -> None:
    """Close the server, wait for any run in progress and its answer, delete uploads."""
    server.server_close()
    app = server.app
    if not app.busy.acquire(blocking=False):
        print("Waiting for the current run to finish...", flush=True)
        app.busy.acquire()
    try:
        app.stopping = True
        app.last = None  # it holds full numbers
        app.undo = None  # it holds the removed account's bytes
        app.clear_uploads()
    finally:
        app.busy.release()
    # The program ends after this, so let the page get its run's results first.
    # Not for ever: a browser that stopped reading must not keep us here.
    with app.sending:
        app.sending.wait_for(lambda: app.unsent == 0, timeout=SEND_TIMEOUT_SECONDS)


def main(argv: Optional[List[str]] = None) -> int:
    """Start the page; return the exit code when it stops."""
    parser = argparse.ArgumentParser(prog="python -m scrubber.ui",
                                     description="Open the scrubber as a page in your browser. "
                                                 "Runs only on this computer.")
    parser.add_argument("--settings", type=Path, help="settings file (default: settings.ini)")
    parser.add_argument("--no-browser", action="store_true",
                        help="don't open the browser; just print the address")
    args = parser.parse_args(argv)

    path = args.settings
    if path is None:
        path = DEFAULT_SETTINGS_FILE
        if ensure_settings_file(path):
            print(f"Created {path.name} from settings.example.ini; edit it to change defaults.")
    try:
        settings = load_settings(path)
    except SettingsError as exc:
        print(f"error: {clean(exc)}", file=sys.stderr)
        return EXIT_NOTHING_DONE
    leftovers = (remove_leftovers(settings.output_folder) +
                 remove_leftovers(Path(tempfile.gettempdir()), UPLOAD_PREFIX))
    for kept in leftovers:
        print(f"Note: {kept} is in use or was left by a crash in the last few minutes; "
              f"it is removed automatically once inactive.")

    server = make_server(path)
    app = server.app
    print(f"Scrubber page: {app.url}", flush=True)
    print("Only this computer can open it. Keep this window open; "
          "press Ctrl+C here to stop.", flush=True)
    if not args.no_browser:
        webbrowser.open(app.url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop(server)
    print("Scrubber page stopped.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
