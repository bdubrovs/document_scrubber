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
    2. The page clears any earlier upload, sends each chosen file
       (POST /api/upload), then asks for a run (POST /api/run) with the
       mode and "show originals" choice for this run.
    3. The uploaded COPIES sit in a private hidden folder inside the output
       folder. run_scrub() scrubs them into the output folder, then the copies
       are deleted. Your original files are never touched at all.
    4. The page shows each file's replacements (masked unless "show
       originals"), warnings, failures and numbers to review, and offers each
       output for download (GET /api/download/<n>).
    5. Quit (POST /api/quit) or Ctrl+C stops the server and removes uploads.

KEY RULES (security)
    * Listens on 127.0.0.1 only; there is no option to listen elsewhere.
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
    * Limits: 200 MB a file, 1 GB and 500 files a run. Uploaded names are cut
      to their last part (no folders, so "../x" can't escape) and hidden
      names are refused.
    * Only one run (or upload) at a time; a second gets 409 "busy".
    * Downloads are limited to the outputs of the latest run.
    * Request lines are not logged, so the secret never lands in a log.
    * Error messages go through safe_error(), which blanks out numbers.
"""

from __future__ import annotations

import argparse
import hmac
import json
import secrets
import shutil
import sys
import tempfile
import threading
import urllib.parse
import webbrowser
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Dict, List, Optional

from scrubber.handlers import supported_extensions
from scrubber.report import clean, safe_error, shown_original, shown_review
from scrubber.run import EXIT_NOTHING_DONE, RunResult, run_scrub
from scrubber.settings import (
    DEFAULT_SETTINGS_FILE,
    Settings,
    SettingsError,
    ensure_settings_file,
    load_settings,
)

HOST = "127.0.0.1"
MAX_FILE_BYTES = 200 * 1024 * 1024
MAX_RUN_BYTES = 1024 * 1024 * 1024
MAX_FILES = 500
MAX_JSON_BYTES = 10 * 1024
MAX_NAME_LENGTH = 200
CHUNK = 1024 * 1024
UPLOAD_PREFIX = ".ui-uploads-"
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


class App:
    """What the server remembers between requests.

    settings_path  the settings file, re-read on every request so edits to
                   it apply without restarting
    port           the port the server listens on
    token          the secret every request must carry
    """

    def __init__(self, settings_path: Path, port: int = 0):
        self.settings_path = settings_path
        self.port = port
        self.token = secrets.token_urlsafe(32)
        self.busy = threading.Lock()          # one run or upload at a time
        self.uploads: Optional[Path] = None   # private folder of uploaded copies
        self.uploaded: List[str] = []         # names stored there, in order
        self.uploaded_bytes = 0
        self.outputs: List[Optional[Path]] = []  # latest run's outputs
        self.output_folder: Optional[Path] = None

    # ------------------------------------------------------------ settings
    def settings(self) -> Settings:
        """Read the settings file again (raises SettingsError)."""
        return load_settings(self.settings_path)

    @property
    def url(self) -> str:
        return f"http://{HOST}:{self.port}/?t={self.token}"

    def allowed_hosts(self) -> set:
        return {f"{HOST}:{self.port}", f"localhost:{self.port}"}

    def allowed_origins(self) -> set:
        return {f"http://{host}" for host in self.allowed_hosts()}

    # ------------------------------------------------------------- uploads
    def clear_uploads(self) -> None:
        """Delete every uploaded copy and the folder holding them."""
        if self.uploads is not None:
            shutil.rmtree(self.uploads, ignore_errors=True)
        self.uploads, self.uploaded, self.uploaded_bytes = None, [], 0

    def upload_folder(self, settings: Settings) -> Path:
        """The private (owner-only) folder for this batch's uploads."""
        if self.uploads is None:
            settings.output_folder.mkdir(parents=True, exist_ok=True)
            self.uploads = Path(tempfile.mkdtemp(prefix=UPLOAD_PREFIX, dir=settings.output_folder))
        return self.uploads


def clean_upload_name(raw: str) -> str:
    """A safe file name from what the browser sent, or "" if unusable.

    Keeps only the last part of any path ("C:\\a\\b.csv" or "../b.csv" ->
    "b.csv"), drops control characters, replaces characters Windows forbids,
    and refuses hidden names, "." and "..".
    """
    name = raw.replace("\\", "/").rsplit("/", 1)[-1]
    name = "".join(ch for ch in name if ch.isprintable())
    name = "".join("_" if ch in _BAD_NAME_CHARS else ch for ch in name).strip().rstrip(".")
    if not name or name.startswith(".") or len(name) > MAX_NAME_LENGTH:
        return ""
    return name


def unique_name(name: str, taken: List[str]) -> str:
    """name, or name with " (2)", " (3)" ... if already taken (case ignored)."""
    lowered = {t.casefold() for t in taken}
    stem, dot, suffix = name.rpartition(".")
    if not dot:
        stem, suffix = name, ""
    candidate, count = name, 1
    while candidate.casefold() in lowered:
        count += 1
        candidate = f"{stem} ({count})" + (f".{suffix}" if suffix else "")
    return candidate


def remove_leftover_uploads(output_folder: Path) -> None:
    """Delete upload folders left behind by a run that crashed."""
    if not output_folder.is_dir():
        return
    for path in output_folder.iterdir():
        if path.name.startswith(UPLOAD_PREFIX) and path.is_dir() and not path.is_symlink():
            shutil.rmtree(path, ignore_errors=True)


def result_json(result: RunResult, show_originals: bool, output_folder: Path) -> Dict:
    """A run's results in the shape the page shows them."""
    files = []
    for index, report in enumerate(result.reports):
        entry = {"name": clean(report.name), "status": "ok", "message": "",
                 "replacements": [], "warnings": [], "review": [], "review_more": 0,
                 "download": None}
        if report.error is not None:
            entry.update(status="failed", message=safe_error(report.error))
        elif report.result.skipped:
            entry.update(status="skipped", message=clean(report.result.skipped))
        else:
            entry["replacements"] = [
                {"location": clean(r.location), "kind": r.kind,
                 "original": shown_original(r, show_originals),
                 "replacement": clean(r.replacement), "new": r.new_id}
                for r in report.result.replacements]
            entry["warnings"] = [clean(w) for w in report.result.warnings]
            entry["review"] = [{"location": clean(i.location), "number": shown_review(i, show_originals)}
                               for i in report.review]
            entry["review_more"] = report.review_more
            if result.outputs[index] is not None:
                entry["download"] = index
        files.append(entry)
    return {"exit_code": result.exit_code, "error": result.error, "files": files,
            "dictionary_note": clean(result.dictionary_note),
            "output_folder": clean(str(output_folder)), "show_originals": show_originals}


class Handler(BaseHTTPRequestHandler):
    """Answers the page's requests. self.server.app holds the shared state."""

    server_version = "scrubber"
    sys_version = ""

    @property
    def app(self) -> App:
        return self.server.app

    # ------------------------------------------------------------- output
    def log_message(self, format, *args):  # noqa: A002 (name set by the base class)
        """Log nothing: request lines carry the secret."""

    def _send(self, status: int, body: bytes, content_type: str, extra: Optional[Dict] = None):
        self.send_response(status)
        for name, value in {**SECURITY_HEADERS, **(extra or {})}.items():
            self.send_header(name, value)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status: int, data: Dict):
        self._send(status, json.dumps(data).encode("utf-8"), "application/json; charset=utf-8")

    def _error(self, status: int, message: str):
        self._json(status, {"error": message})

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

    # ------------------------------------------------------------- routes
    def do_GET(self):  # noqa: N802 (name set by the base class)
        if not self._allowed(post=False):
            return
        path = urllib.parse.urlsplit(self.path).path
        if path in STATIC_FILES:
            return self._static(path)
        if path == "/api/settings":
            return self._settings()
        if path.startswith("/api/download/"):
            return self._download(path[len("/api/download/"):])
        self._error(404, "not found")

    def do_POST(self):  # noqa: N802
        if not self._allowed(post=True):
            return
        if self.headers.get("Transfer-Encoding"):
            return self._error(411, "send a Content-Length")
        path = urllib.parse.urlsplit(self.path).path
        routes = {"/api/clear": self._clear, "/api/upload": self._upload,
                  "/api/run": self._run, "/api/quit": self._quit}
        if path not in routes:
            return self._error(404, "not found")
        routes[path]()

    def _static(self, path: str):
        name, content_type = STATIC_FILES[path]
        body = (STATIC / name).read_text(encoding="utf-8")
        # The page's own files are linked with the secret, so they pass the check.
        body = body.replace("{{TOKEN}}", self.app.token)
        self._send(200, body.encode("utf-8"), content_type)

    def _settings(self):
        try:
            s = self.app.settings()
        except SettingsError as exc:
            return self._error(500, f"settings problem: {clean(exc)}")
        self._json(200, {
            "settings_file": clean(str(s.settings_file)), "dictionary": clean(str(s.dictionary)),
            "output_folder": clean(str(s.output_folder)), "mode": s.mode,
            "show_originals": s.show_originals, "review_numbers": s.review_numbers,
            "supported": supported_extensions(),
            "limits": {"file_bytes": MAX_FILE_BYTES, "run_bytes": MAX_RUN_BYTES, "files": MAX_FILES}})

    def _read_json(self) -> Optional[Dict]:
        """The request's JSON body (small), or None after sending an error."""
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_JSON_BYTES:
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
        if not self.app.busy.acquire(blocking=False):
            return self._error(409, "busy: a run is in progress")
        try:
            self.app.clear_uploads()
        finally:
            self.app.busy.release()
        self._json(200, {"ok": True})

    def _upload(self):
        app = self.app
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
        name = clean_upload_name(query.get("name", [""])[0])
        try:
            length = int(self.headers.get("Content-Length") or "")
        except ValueError:
            return self._error(411, "send a Content-Length")
        if not name:
            return self._error(400, "file name not allowed (empty, hidden or too long)")
        if length > MAX_FILE_BYTES:
            return self._error(413, "file too large (limit 200 MB)")
        if not app.busy.acquire(blocking=False):
            return self._error(409, "busy: a run is in progress")
        try:
            if len(app.uploaded) >= MAX_FILES:
                return self._error(413, f"too many files (limit {MAX_FILES})")
            if app.uploaded_bytes + length > MAX_RUN_BYTES:
                return self._error(413, "files too large in total (limit 1 GB)")
            try:
                folder = app.upload_folder(app.settings())
            except (SettingsError, OSError) as exc:
                return self._error(500, f"can't store the file: {safe_error(exc)}")
            stored = unique_name(name, app.uploaded)
            target = folder / stored
            remaining = length
            with open(target, "wb") as handle:
                while remaining:
                    chunk = self.rfile.read(min(CHUNK, remaining))
                    if not chunk:
                        break
                    handle.write(chunk)
                    remaining -= len(chunk)
            if remaining:
                target.unlink(missing_ok=True)
                return self._error(400, "upload ended early")
            app.uploaded.append(stored)
            app.uploaded_bytes += length
        finally:
            app.busy.release()
        self._json(200, {"name": stored, "size": length})

    def _run(self):
        app = self.app
        options = self._read_json()
        if options is None:
            return
        mode = options.get("mode")
        show = options.get("show_originals")
        if mode not in (None, "dictionary", "last3") or show not in (None, True, False):
            return self._error(400, "bad options")
        if not app.busy.acquire(blocking=False):
            return self._error(409, "busy: a run is in progress")
        try:
            try:
                settings = app.settings()
            except SettingsError as exc:
                return self._error(500, f"settings problem: {clean(exc)}")
            changes = {k: v for k, v in (("mode", mode), ("show_originals", show)) if v is not None}
            settings = replace(settings, **changes)
            if not app.uploaded:
                return self._error(400, "no files uploaded")
            try:
                result = run_scrub([app.uploads], settings)
            finally:
                app.clear_uploads()  # the copies are never kept
            app.outputs = result.outputs if result.exit_code != EXIT_NOTHING_DONE else []
            app.output_folder = settings.output_folder
            self._json(200, result_json(result, settings.show_originals, settings.output_folder))
        finally:
            app.busy.release()

    def _download(self, which: str):
        app = self.app
        if not which.isdigit() or int(which) >= len(app.outputs) or app.outputs[int(which)] is None:
            return self._error(404, "not found")
        path = app.outputs[int(which)]
        # Only files inside the output folder, and only if still there.
        root = app.output_folder.resolve()
        resolved = path.resolve()
        if root not in resolved.parents or not resolved.is_file():
            return self._error(404, "not found")
        quoted = urllib.parse.quote(path.name)
        self._send(200, resolved.read_bytes(), "application/octet-stream",
                   {"Content-Disposition": f"attachment; filename*=UTF-8''{quoted}"})

    def _quit(self):
        self._json(200, {"ok": True})
        # shutdown() waits for serve_forever() to stop, so call it from
        # another thread, not this request's.
        threading.Thread(target=self.server.shutdown, daemon=True).start()


def make_server(settings_path: Path, port: int = 0) -> ThreadingHTTPServer:
    """Create (not start) the server on 127.0.0.1. server.app holds the state."""
    app = App(settings_path)
    server = ThreadingHTTPServer((HOST, port), Handler)
    server.daemon_threads = True
    app.port = server.server_address[1]
    server.app = app
    return server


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
    remove_leftover_uploads(settings.output_folder)

    server = make_server(path)
    app = server.app
    print(f"Scrubber page: {app.url}", flush=True)
    print("Only this computer can open it. Keep this window open; click Quit on the page "
          "or press Ctrl+C here to stop.", flush=True)
    if not args.no_browser:
        webbrowser.open(app.url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        app.clear_uploads()
    print("Scrubber page stopped.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
