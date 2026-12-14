"""
WHAT IS UNDER TEST
    scrubber/ui.py, the local page's server: its security checks (secret,
    address, origin, loopback only, headers), uploads, runs, downloads,
    Quit, clean-up, and the page's own files.

HOW IT WORKS
    Each test starts a real server on 127.0.0.1 in a background thread and
    talks to it with http.client, exactly as a browser would. The test
    network guard (conftest.py) allows loopback only, so nothing leaves the
    computer. Files and the dictionary live in pytest's tmp_path. Every
    number is made up.
"""

from __future__ import annotations

import http.client
import json
import threading
import urllib.parse
from pathlib import Path

import pytest

from scrubber import ui
from tests.conftest import SAMPLE_ROWS, read_dictionary, write_dictionary

CSV = b"Name,SSN,Account Number,Ref\nAnn,123-45-6789,000012345,98765432\nBob,234-56-7890,44556677,11\n"


class Page:
    """A running server plus helpers to call it like the page's script does."""

    def __init__(self, root: Path):
        self.root = root
        self.dictionary = write_dictionary(root / "accounts.xlsx", SAMPLE_ROWS)
        self.out = root / "out"
        self.settings = root / "s.ini"
        self.settings.write_text(f"[paths]\ndictionary = {self.dictionary}\noutput_folder = {self.out}\n")
        self.server = ui.make_server(self.settings)
        self.app = self.server.app
        self.port = self.app.port
        # A short poll interval so shutdown() returns quickly between tests.
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       kwargs={"poll_interval": 0.02}, daemon=True)
        self.thread.start()

    def stop(self):
        self.server.shutdown()
        self.server.server_close()
        self.app.clear_uploads()

    def request(self, method, path, body=None, headers=None, token=True, origin=True, host=None):
        """Send one request; return (status, headers dict, body bytes)."""
        all_headers = {"Host": host or f"127.0.0.1:{self.port}"}
        if token:
            all_headers[ui.TOKEN_HEADER] = self.app.token
        if origin and method == "POST":
            all_headers["Origin"] = f"http://127.0.0.1:{self.port}"
        all_headers.update(headers or {})
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        try:
            connection.request(method, path, body=body, headers=all_headers)
            response = connection.getresponse()
            return response.status, dict(response.getheaders()), response.read()
        finally:
            connection.close()

    def json(self, method, path, body=None, **kwargs):
        status, _, data = self.request(method, path, body, **kwargs)
        return status, json.loads(data or b"{}")

    def upload(self, name, data):
        return self.json("POST", f"/api/upload?name={urllib.parse.quote(name)}", data)

    def run(self, **options):
        return self.json("POST", "/api/run", json.dumps(options).encode(),
                         headers={"Content-Type": "application/json"})


@pytest.fixture
def page(tmp_path):
    running = Page(tmp_path)
    yield running
    running.stop()


# ---------------------------------------------------------------------------
# Security checks
# ---------------------------------------------------------------------------

# Scenario: the server starts.
# Protects: it listens on 127.0.0.1 only, so other computers can't reach it.
# A failure means anyone on the network could use the page.
def test_listens_on_loopback_only(page):
    assert page.server.server_address[0] == "127.0.0.1"
    assert page.app.url.startswith(f"http://127.0.0.1:{page.port}/?t=")


# Scenario: requests with a missing or wrong secret, to every endpoint.
# Protects: nothing works without the secret from the startup address.
# A failure means another program or website could use the page.
@pytest.mark.parametrize("method, path", [
    ("GET", "/"), ("GET", "/app.js"), ("GET", "/api/settings"), ("GET", "/api/download/0"),
    ("POST", "/api/clear"), ("POST", "/api/upload?name=a.csv"), ("POST", "/api/run"),
    ("POST", "/api/quit"),
])
@pytest.mark.parametrize("bad", ["missing", "wrong"])
def test_secret_required(page, method, path, bad):
    headers = {} if bad == "missing" else {ui.TOKEN_HEADER: "wrong-secret"}
    status, _, body = page.request(method, path, b"x" if method == "POST" else None,
                                   headers=headers, token=False)
    assert status == 403 and b"secret" in body
    assert page.thread.is_alive()  # Quit without the secret did nothing


# Scenario: the secret given in the address instead of the header.
# Protects: links (page load, downloads) work with ?t=<secret>.
# A failure means the page itself can't load.
def test_secret_in_address(page):
    status, _, body = page.request("GET", f"/?t={page.app.token}", token=False)
    assert status == 200 and b"Document scrubber" in body
    assert f"/app.js?t={page.app.token}".encode() in body


# Scenario: a request naming another host (a domain pointed at 127.0.0.1).
# Protects: DNS-rebinding attacks from websites are refused.
# A failure means a malicious website could drive the page.
@pytest.mark.parametrize("host", ["evil.example:{port}", "127.0.0.1:1", "localhost"])
def test_wrong_host_refused(page, host):
    status, _, body = page.request("GET", "/api/settings", host=host.format(port=page.port))
    assert status == 403 and b"wrong address" in body


# Scenario: "localhost" instead of 127.0.0.1 in the address.
# Protects: both names for this computer work.
# A failure means typing localhost gives a confusing refusal.
def test_localhost_allowed(page):
    status, _, _ = page.request("GET", "/api/settings", host=f"localhost:{page.port}")
    assert status == 200


# Scenario: POSTs with no Origin, or from another site.
# Protects: other websites can't submit to the page, even with the secret.
# A failure means cross-site requests could start runs.
@pytest.mark.parametrize("origin", [None, "http://evil.example", "null"])
def test_cross_site_post_refused(page, origin):
    headers = {"Origin": origin} if origin else {}
    status, _, body = page.request("POST", "/api/clear", b"", headers=headers, origin=False)
    assert status == 403 and b"did not come from the scrubber page" in body


# Scenario: any response.
# Protects: the browser is told to load nothing from outside, never frame
# the page, not guess types, not pass the address on, and not cache.
# A failure means the page could load outside content or leak its secret.
def test_security_headers(page):
    _, headers, _ = page.request("GET", "/api/settings")
    assert "default-src 'none'" in headers["Content-Security-Policy"]
    assert "frame-ancestors 'none'" in headers["Content-Security-Policy"]
    assert headers["X-Frame-Options"] == "DENY"
    assert headers["X-Content-Type-Options"] == "nosniff"
    assert headers["Referrer-Policy"] == "no-referrer"
    assert headers["Cache-Control"] == "no-store"


# Scenario: chunked upload (no Content-Length), unknown paths, bad JSON.
# Protects: requests the server doesn't expect are refused cleanly.
# A failure means unbounded uploads or crashes on odd requests.
def test_odd_requests_refused(page):
    status, _, _ = page.request("POST", "/api/upload?name=a.csv", b"x",
                                headers={"Transfer-Encoding": "chunked"})
    assert status == 411
    assert page.request("GET", "/nope")[0] == 404
    assert page.request("POST", "/api/nope", b"")[0] == 404
    assert page.json("POST", "/api/run", b"not json")[0] == 400
    assert page.json("POST", "/api/run", b"[1]")[0] == 400
    assert page.json("POST", "/api/run", b"x" * (ui.MAX_JSON_BYTES + 1))[0] == 413
    assert page.run(mode="everything")[0] == 400
    assert page.run()[0] == 400  # nothing uploaded


# ---------------------------------------------------------------------------
# Settings, uploads and runs
# ---------------------------------------------------------------------------

# Scenario: the page asks for the current settings.
# Protects: it shows the dictionary, output folder, mode and limits.
# A failure means the page shows the wrong settings.
def test_settings(page):
    status, data = page.json("GET", "/api/settings")
    assert status == 200
    assert data["dictionary"] == str(page.dictionary) and data["output_folder"] == str(page.out)
    assert data["mode"] == "dictionary" and data["review_numbers"] is True
    assert ".csv" in data["supported"] and data["limits"]["files"] == ui.MAX_FILES


# Scenario: a broken settings file.
# Protects: a clear error on the page instead of a crash.
# A failure means the page breaks without saying why.
def test_bad_settings_shown(page):
    page.settings.write_text("[nope]\n")
    status, data = page.json("GET", "/api/settings")
    assert status == 500 and "unknown section" in data["error"]
    assert page.upload("a.csv", b"x")[0] == 500
    page.settings.write_text(f"[paths]\ndictionary = {page.dictionary}\noutput_folder = {page.out}\n")
    assert page.upload("a.csv", b"x")[0] == 200
    page.settings.write_text("[nope]\n")
    assert page.run()[0] == 500


# Scenario: upload a CSV and an unsupported file, then run.
# Protects: the full flow: scrubbed output in the output folder, new
# dictionary row, masked results, numbers to review, skipped file, and the
# uploaded copies deleted.
# A failure means the page gives different results from the command line,
# or keeps copies of the originals.
def test_upload_and_run(page):
    assert page.json("POST", "/api/clear", b"")[0] == 200
    assert page.upload("clients.csv", CSV) == (200, {"name": "clients.csv", "size": len(CSV)})
    assert page.upload("notes.txt", b"hello")[0] == 200
    upload_folder = page.app.uploads
    assert upload_folder.parent == page.out and upload_folder.name.startswith(".ui-uploads-")
    status, data = page.run()
    assert status == 200 and data["exit_code"] == 0
    files = {f["name"]: f for f in data["files"]}
    csv_result = files["clients.csv"]
    assert csv_result["status"] == "ok" and csv_result["download"] is not None
    assert [r["replacement"] for r in csv_result["replacements"]] == ["XXX-XX-XXXX", "ACC001", "XXX-XX-XXXX", "ACC004"]
    assert csv_result["replacements"][3]["new"] is True
    assert csv_result["replacements"][0]["original"] == "***-**-6789"
    assert csv_result["review"] == [{"location": "row 2, column D (Ref)", "number": "*****432"}]
    assert files["notes.txt"]["status"] == "skipped" and files["notes.txt"]["download"] is None
    assert "1 new row" in data["dictionary_note"]
    assert "123-45-6789" not in json.dumps(data)
    assert (page.out / "clients.csv").read_bytes().startswith(b"Name,SSN,Account Number,Ref\nAnn,XXX-XX-XXXX,ACC001")
    assert not upload_folder.exists() and page.app.uploads is None
    assert ("44556677", "ACC004") in read_dictionary(page.dictionary)


# Scenario: this run's options: last-3-digits mode and show originals.
# Protects: the page's choices override settings.ini for that run only.
# A failure means the page's options are ignored.
def test_run_options(page):
    page.upload("clients.csv", CSV)
    status, data = page.run(mode="last3", show_originals=True)
    assert status == 200 and data["show_originals"] is True
    first = data["files"][0]["replacements"]
    assert first[1] == {"location": "row 2, column C (Account Number)", "kind": "account",
                        "original": "000012345", "replacement": "******345", "new": False}
    assert read_dictionary(page.dictionary) == SAMPLE_ROWS  # last3 never adds rows


# Scenario: download a run's output, and try other indexes.
# Protects: only the latest run's outputs can be downloaded, with a safe
# file name; anything else is 404.
# A failure means the page could serve other files from the computer.
def test_download(page):
    assert page.request("GET", "/api/download/0")[0] == 404  # no run yet
    page.upload("Statement 123-45-6789.csv", CSV)
    page.upload("notes.txt", b"hello")
    _, data = page.run()
    index = data["files"][0]["download"]
    status, headers, body = page.request("GET", f"/api/download/{index}")
    assert status == 200 and b"XXX-XX-XXXX" in body and b"123-45-6789" not in body
    assert headers["Content-Disposition"] == "attachment; filename*=UTF-8''Statement%20XXX-XX-XXXX.csv"
    for bad in ("1", "2", "-1", "x", "..%2F..%2Fs.ini", "0/../../s.ini"):
        assert page.request("GET", f"/api/download/{bad}")[0] == 404, bad
    (page.out / "Statement XXX-XX-XXXX.csv").unlink()
    assert page.request("GET", f"/api/download/{index}")[0] == 404  # gone from disk


# Scenario: an output path that resolves outside the output folder (a link
# placed there after the run).
# Protects: downloads never leave the output folder.
# A failure means a planted link could serve any file.
def test_download_outside_output_refused(page, tmp_path):
    private_file = tmp_path / "private.txt"
    private_file.write_text("private")
    page.out.mkdir(exist_ok=True)
    link = page.out / "link.csv"
    link.symlink_to(private_file)
    page.app.outputs, page.app.output_folder = [link], page.out
    assert page.request("GET", "/api/download/0")[0] == 404


# Scenario: upload names with folders, hidden names, odd characters and
# repeats.
# Protects: names are cut to their last part (no escaping the upload
# folder), hidden ones refused, Windows-forbidden characters replaced, and
# repeats numbered.
# A failure means an upload could be written outside its folder.
def test_upload_names(page):
    assert page.upload("../../escape.csv", b"a")[1]["name"] == "escape.csv"
    assert page.upload("C:\\Users\\x\\win.csv", b"a")[1]["name"] == "win.csv"
    assert page.upload("escape.csv", b"a")[1]["name"] == "escape (2).csv"
    assert page.upload("ESCAPE.csv", b"a")[1]["name"] == "ESCAPE (3).csv"
    assert page.upload('a<b>:"c|d?*.csv', b"a")[1]["name"] == "a_b___c_d__.csv"
    for bad in (".hidden.csv", "..", "", "x" * (ui.MAX_NAME_LENGTH + 1)):
        assert page.upload(bad, b"a")[0] == 400, bad
    stored = sorted(p.name for p in page.app.uploads.iterdir())
    assert stored == sorted(page.app.uploaded)
    assert not (page.root / "escape.csv").exists()


# Scenario: unit-level checks of the name helpers.
# Protects: control characters dropped, trailing dots removed, names
# without an extension numbered correctly.
# A failure means odd names slip through or collide.
def test_name_helpers():
    assert ui.clean_upload_name("a\x1b[2Jb.csv") == "a[2Jb.csv"
    assert ui.clean_upload_name("report.csv...") == "report.csv"
    assert ui.unique_name("README", ["README"]) == "README (2)"


# Scenario: uploads over the size and count limits.
# Protects: oversized files and batches are refused and nothing is kept.
# A failure means one upload could fill the disk.
def test_upload_limits(page, monkeypatch):
    monkeypatch.setattr(ui, "MAX_FILE_BYTES", 10)
    status, data = page.upload("big.csv", b"x" * 11)
    assert status == 413 and "too large" in data["error"]
    monkeypatch.setattr(ui, "MAX_RUN_BYTES", 15)
    assert page.upload("a.csv", b"x" * 10)[0] == 200
    assert page.upload("b.csv", b"x" * 10)[0] == 413
    monkeypatch.setattr(ui, "MAX_FILES", 1)
    assert page.upload("c.csv", b"x")[0] == 413
    assert page.app.uploaded == ["a.csv"]
    assert sorted(p.name for p in page.app.uploads.iterdir()) == ["a.csv"]


# Scenario: an upload whose body is shorter than its Content-Length (the
# browser tab closed mid-upload).
# Protects: the partial file is deleted, not scrubbed later.
# A failure means half a file is treated as a whole one.
def test_upload_cut_short(page):
    connection = http.client.HTTPConnection("127.0.0.1", page.port, timeout=30)
    connection.putrequest("POST", "/api/upload?name=a.csv", skip_host=True)
    for name, value in {"Host": f"127.0.0.1:{page.port}", ui.TOKEN_HEADER: page.app.token,
                        "Origin": f"http://127.0.0.1:{page.port}", "Content-Length": "100"}.items():
        connection.putheader(name, value)
    connection.endheaders()
    connection.send(b"only a few bytes")
    connection.sock.shutdown(1)  # no more data from us
    response = connection.getresponse()
    assert response.status == 400
    connection.close()
    assert page.app.uploaded == []


# Scenario: an upload with no usable Content-Length.
# Protects: a clear refusal.
# A failure means the server waits forever or crashes.
def test_upload_without_length(page):
    status, _, _ = page.request("POST", "/api/upload?name=a.csv", None,
                                headers={"Content-Length": "abc"})
    assert status == 411


# Scenario: a request while a run is in progress.
# Protects: one run at a time; uploads, clears and runs get 409 "busy".
# A failure means two runs could change the dictionary at once.
def test_busy(page):
    page.app.busy.acquire()
    try:
        assert page.upload("a.csv", b"x")[0] == 409
        assert page.json("POST", "/api/clear", b"")[0] == 409
        assert page.run()[0] == 409
    finally:
        page.app.busy.release()


# Scenario: the dictionary is open in Excel when Scrub is clicked.
# Protects: a clear error, nothing written, the uploads still deleted.
# A failure means outputs without their dictionary rows, or kept copies.
def test_locked_dictionary(page):
    (page.root / "~$accounts.xlsx").write_text("lock")
    page.upload("clients.csv", CSV)
    status, data = page.run()
    assert status == 200 and data["exit_code"] == 2 and "open in Excel" in data["error"]
    assert data["files"] == [] and not list(page.out.glob("*.csv"))
    assert page.app.uploads is None and page.app.outputs == []


# Scenario: Quit.
# Protects: the server stops and the uploaded copies are removed.
# A failure means the program keeps running or leaves copies behind.
def test_quit(page):
    page.upload("clients.csv", CSV)
    status, _ = page.json("POST", "/api/quit", b"")
    assert status == 200
    page.thread.join(timeout=10)
    assert not page.thread.is_alive()
    page.server.server_close()
    page.app.clear_uploads()
    assert not [p for p in page.out.iterdir() if p.name.startswith(".ui-uploads-")]


# ---------------------------------------------------------------------------
# Start-up and clean-up
# ---------------------------------------------------------------------------

# Scenario: upload folders left behind by a crash.
# Protects: they are removed at the next start; other files are not.
# A failure means copies of originals pile up in the output folder.
def test_leftover_uploads_removed(tmp_path):
    (tmp_path / ".ui-uploads-old").mkdir()
    (tmp_path / ".ui-uploads-old" / "a.csv").write_text("SSN 123-45-6789")
    (tmp_path / "keep.csv").write_text("x")
    (tmp_path / ".ui-uploads-file").write_text("not a folder")
    ui.remove_leftover_uploads(tmp_path)
    assert sorted(p.name for p in tmp_path.iterdir()) == [".ui-uploads-file", "keep.csv"]
    ui.remove_leftover_uploads(tmp_path / "missing")  # no error


# Scenario: start the page from the command line, then stop it (Ctrl+C).
# Protects: it prints the address, opens the browser unless --no-browser,
# cleans up leftovers and exits 0; a bad settings file exits 2.
# A failure means the page can't be started or stopped normally.
def test_main(tmp_path, monkeypatch, capsys):
    settings = tmp_path / "s.ini"
    settings.write_text(f"[paths]\ndictionary = {tmp_path / 'd.xlsx'}\noutput_folder = {tmp_path / 'out'}\n"
                        "[accounts]\nmode = last3\n")
    (tmp_path / "out" / ".ui-uploads-old").mkdir(parents=True)
    opened = []
    monkeypatch.setattr(ui.webbrowser, "open", opened.append)

    def interrupt(self, *args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(ui.ThreadingHTTPServer, "serve_forever", interrupt)
    assert ui.main(["--settings", str(settings)]) == 0
    out = capsys.readouterr().out
    assert "Scrubber page: http://127.0.0.1:" in out and "stopped" in out
    assert len(opened) == 1 and opened[0].startswith("http://127.0.0.1:")
    assert not (tmp_path / "out" / ".ui-uploads-old").exists()
    assert ui.main(["--settings", str(settings), "--no-browser"]) == 0
    assert len(opened) == 1
    settings.write_text("[nope]\n")
    assert ui.main(["--settings", str(settings)]) == 2
    assert "unknown section" in capsys.readouterr().err


# Scenario: no --settings, and no settings.ini yet.
# Protects: like the command line, settings.ini is created from the example.
# A failure means a first-time user can't start the page.
def test_main_creates_settings(tmp_path, monkeypatch, capsys):
    target = tmp_path / "settings.ini"
    monkeypatch.setattr(ui, "DEFAULT_SETTINGS_FILE", target)
    monkeypatch.setattr(ui.webbrowser, "open", lambda url: None)
    monkeypatch.setattr(ui.ThreadingHTTPServer, "serve_forever",
                        lambda self, *a, **k: (_ for _ in ()).throw(KeyboardInterrupt))
    assert ui.main([]) == 0
    assert target.exists() and "Created settings.ini" in capsys.readouterr().out
