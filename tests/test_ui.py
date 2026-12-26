"""
WHAT IS UNDER TEST
    scrubber/ui.py, the local page's server: its security checks (secret,
    address, origin, loopback only, headers), uploads, runs, downloads,
    stopping, clean-up, and the page's own files.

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
import re
import tempfile
import threading
import urllib.parse
from dataclasses import replace
from pathlib import Path

import pymupdf
import pytest

from scrubber import run as run_module
from scrubber import ui
from scrubber.handlers import FileResult
from scrubber.report import FileReport
from scrubber.run import RunResult
from scrubber.scrub import Replacement
from scrubber.suspects import Sighting, collect_suspects
from tests.conftest import SAMPLE_ROWS, read_dictionary, write_dictionary

CSV = b"Name,SSN,Account Number,Ref\nAnn,123-45-6789,000012345,98765432\nBob,234-56-7890,44556677,11\n"


class Page:
    """A running server plus helpers to call it like the page's script does.

    root  the test's tmp_path; holds the settings, dictionary and output
    """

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
        self.batch = None  # the batch ID the helpers use, like the page's script

    def stop(self):
        """Stop the server and remove anything it left."""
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
        """Send one request; return (status, decoded JSON body)."""
        status, _, data = self.request(method, path, body, **kwargs)
        return status, json.loads(data or b"{}")

    def new_batch(self):
        """Start a batch like the page's Scrub button; return (status, data)."""
        status, data = self.json("POST", "/api/clear", b"")
        self.batch = data.get("batch")
        return status, data

    def upload(self, name, data, batch=None):
        """Upload one file into the current batch (starting one if needed)."""
        if self.batch is None and batch is None:
            self.new_batch()
        batch = batch or self.batch
        return self.json("POST", f"/api/upload?name={urllib.parse.quote(name)}&batch={batch}", data)

    def save_settings(self, **sections):
        """Save settings like the Settings tab's Save button; return (status, data)."""
        return self.json("POST", "/api/settings/save", json.dumps({"values": sections}).encode(),
                         headers={"Content-Type": "application/json"})

    def run(self, **options):
        """Ask for a run of the current batch with these options."""
        options.setdefault("batch", self.batch)
        return self.json("POST", "/api/run", json.dumps(options).encode(),
                         headers={"Content-Type": "application/json"})

    def confirm(self, accounts=(), ssns=(), denied=(), files=None, **options):
        """Send the files again and confirm, as the page's Scrub again button does.

        accounts, ssns, denied  positions in the latest list
        files                   {name: bytes} to send; default: SUSPECT_FILES
        options                 other body fields, to replace the right ones
        """
        self.new_batch()
        for name, data in (SUSPECT_FILES if files is None else files).items():
            assert self.upload(name, data)[0] == 200
        body = {"batch": self.batch, "run": self.app.run_id, "accounts": list(accounts),
                "ssns": list(ssns), "denied": list(denied), **options}
        return self.json("POST", "/api/confirm", json.dumps(body).encode(),
                         headers={"Content-Type": "application/json"})

    def dict_tab(self, action, **body):
        """Call a Dictionary tab route; return (status, decoded JSON)."""
        return self.json("POST", f"/api/dictionary/{action}",
                         json.dumps(body).encode(),
                         headers={"Content-Type": "application/json"})


@pytest.fixture(autouse=True)
def temp_folder(tmp_path, monkeypatch):
    """The system temp folder, pointed at a folder of this test's own.

    The page keeps uploads there; this keeps tests out of the real one.
    """
    folder = tmp_path / "systemp"
    folder.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(folder))
    return folder


def uploads_in(folder):
    """The page's upload folders in `folder`."""
    return [p for p in folder.iterdir() if p.name.startswith(ui.UPLOAD_PREFIX)]


@pytest.fixture
def page(tmp_path):
    """A running server for one test, stopped afterwards."""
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
    ("POST", "/api/confirm"),
    ("GET", "/api/settings/edit"), ("POST", "/api/settings/save"),
    ("POST", "/api/dictionary/list"), ("POST", "/api/dictionary/add"),
    ("POST", "/api/dictionary/remove"), ("POST", "/api/dictionary/undo"),
])
@pytest.mark.parametrize("bad", ["missing", "wrong"])
def test_secret_required(page, method, path, bad):
    headers = {} if bad == "missing" else {ui.TOKEN_HEADER: "wrong-secret"}
    status, _, body = page.request(method, path, b"x" if method == "POST" else None,
                                   headers=headers, token=False)
    assert status == 403 and b"secret" in body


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
@pytest.mark.parametrize("path", ["/api/clear", "/api/confirm", "/api/settings/save",
                                   "/api/dictionary/add", "/api/dictionary/remove"])
def test_cross_site_post_refused(page, origin, path):
    headers = {"Origin": origin} if origin else {}
    before = page.settings.read_bytes(), page.dictionary.read_bytes()
    # The body would be a valid change on each of these addresses.
    version = page.dict_tab("list")[1]["version"]
    body = json.dumps({"values": {"accounts": {"mode": "last3"}},
                       "version": version, "number": "55566677", "row": 2}).encode()
    status, _, body = page.request("POST", path, body,
                                   headers=headers, origin=False)
    assert status == 403 and b"did not come from the scrubber page" in body
    assert (page.settings.read_bytes(), page.dictionary.read_bytes()) == before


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
    assert page.run(show_originals=1)[0] == 400  # 1 is not true/false
    page.new_batch()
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
    assert page.app.uploads is None
    page.settings.write_text(f"[paths]\ndictionary = {page.dictionary}\noutput_folder = {page.out}\n")
    assert page.upload("a.csv", b"x")[0] == 200
    page.settings.write_text("[nope]\n")
    assert page.run()[0] == 500


# Scenario: upload a CSV and an unsupported file, then run.
# Protects: the full flow: scrubbed output in the output folder, unchanged
# dictionary, masked results, suspected numbers, skipped file, and the
# uploaded copies deleted.
# A failure means the page gives different results from the command line,
# or keeps copies of the originals.
def test_upload_and_run(page):
    status, data = page.new_batch()
    assert status == 200 and len(data["batch"]) == 16
    assert page.upload("clients.csv", CSV) == (200, {"name": "clients.csv", "size": len(CSV)})
    assert page.upload("notes.txt", b"hello")[0] == 200
    upload_folder = page.app.uploads
    # In the private temp folder, never in the (maybe shared) output folder.
    assert upload_folder.parent == Path(tempfile.gettempdir())
    assert upload_folder.name.startswith(ui.UPLOAD_PREFIX) and not page.out.exists()
    status, data = page.run(show_originals=False)
    assert status == 200 and data["exit_code"] == 3
    files = {f["name"]: f for f in data["files"]}
    csv_result = files["clients.csv"]
    assert csv_result["status"] == "ok" and csv_result["download"] is not None
    assert [r["replacement"] for r in csv_result["replacements"]] == ["XXX-XX-XXXX", "ACCT1", "XXX-XX-XXXX"]
    assert csv_result["replacements"][0]["original"] == "***-**-6789"
    assert set(csv_result) == {"name", "status", "message", "replacements", "warnings", "download", "readable"}
    assert csv_result["readable"] == 2
    assert files["notes.txt"]["readable"] == 0
    assert data["suspects"]["unsure"] == {"total": 1, "items": [
        {"number": "*****432", "why": "long number with no label",
         "places": [{"file": "clients.csv", "where": "row 2, column D (Ref)"}],
         "pick": 1,
         "group": "unsure", "account": True, "ssn": True, "twin": False}]}
    assert files["notes.txt"]["status"] == "skipped" and files["notes.txt"]["download"] is None
    assert data["suspects"]["likely"] == {"total": 1, "items": [
        {"number": "*****677", "why": "under an account heading",
         "places": [{"file": "clients.csv", "where": "row 3, column C (Account Number)"}],
         "pick": 0,
         "group": "likely", "account": True, "ssn": True, "twin": False}]}
    assert "123-45-6789" not in json.dumps(data)
    assert (page.out / "clients.csv").read_bytes().startswith(b"Name,SSN,Account Number,Ref\nAnn,XXX-XX-XXXX,ACCT1")
    assert not upload_folder.exists() and page.app.uploads is None
    assert read_dictionary(page.dictionary) == SAMPLE_ROWS


def readable_text(data):
    """All text in a JSON answer with every separator taken out.

    So "8765-4321" can't hide a full number from a search.
    """
    return re.sub(r"[-_ /]", "", json.dumps(data))


# Scenario: a page run whose files hold a suspected number of each group, one
# of them in 25 places, and in a column header; run masked, then with
# originals shown.
# Protects: the results have the warning and, for every group, a total and
# items with exactly the masked number, the reason and every place, also
# more than the command line keeps (20);
# no full number is anywhere in the answer.
# A failure means the page can't show what is still readable, or full account
# numbers reach the browser.
def test_suspects_in_results(page):
    files = {"a.csv": "Note\nAccount AB7654321\n234567890\n" + "ref 99887766\n" * 25}

    def run(**options):
        """Upload the files and run; return the results."""
        page.new_batch()
        for name, text in files.items():
            page.upload(name, text.encode())
        return page.run(**options)[1]

    data = run(show_originals=False)
    assert data["readable_note"] == ("WARNING: 1 likely account number and 1 possible SSN are "
                                     "STILL READABLE in the scrubbed copies.")
    where = [{"file": "a.csv", "where": f"row {n}, column A (Note)"} for n in range(2, 29)]
    assert data["suspects"] == {
        "likely": {"total": 1, "items": [{
            "number": "******321", "why": "after an account word", "places": where[:1],
            "pick": 0, "group": "likely", "account": True, "ssn": False, "twin": False}]},
        "possible_ssn": {"total": 1, "items": [{
            "number": "******890", "why": "9 digits with no label", "places": where[1:2],
            "pick": 1, "group": "possible_ssn", "account": True, "ssn": True, "twin": False}]},
        "unsure": {"total": 1, "items": [{
            "number": "*****766", "why": "long number with no label", "places": where[2:],
            "pick": 2, "group": "unsure", "account": True, "ssn": True, "twin": False}]}}
    assert data["denied"] == [] and data["confirmed"] is None
    for number in ("AB7654321", "7654321", "234567890", "99887766"):
        assert number not in readable_text(data), number
    assert run(show_originals=True)["suspects"]["likely"]["items"][0]["number"] == "AB7654321"


# Scenario: suspected numbers in the names of a scrubbed, a failed and a
# skipped file, one of them also in a column header, written with a dash;
# run with originals masked.
# Protects: no answer holds a full number in any form, and the download still
# has the output's real name.
# A failure means the browser gets account numbers through names or places, or
# saves a file under a name full of stars.
def test_names_masked_in_results(page):
    page.upload("Ref_99887766.csv", b"Ref 9988-7766\nref 0099887766\n")
    page.upload("Account ab7654321.docx", b"not a Word file")
    page.upload("55443322.txt", b"x")
    _, data = page.run(show_originals=False)
    assert [(f["name"], f["status"]) for f in data["files"]] == [
        ("Ref_*****766.csv", "ok"), ("Account ******321.docx", "failed"), ("*****322.txt", "skipped")]
    for number in ("99887766", "7654321", "55443322"):
        assert number not in readable_text(data), number
    _, headers, _ = page.request("GET", f"/api/download/{data['run']}/0")
    assert headers["Content-Disposition"] == (
        "attachment; filename=\"Ref_99887766.csv\"; filename*=UTF-8''Ref_99887766.csv")
    assert (page.out / "Ref_99887766.csv").exists()


# Scenario: more suspected numbers in a group than the page is sent.
# Protects: the items stop at PAGE_ROWS and the total still counts them all;
# with nothing suspected the groups are there and empty, with no note.
# A failure means the page hides numbers in silence, or its script breaks.
def test_suspects_limited_with_total():
    report = FileReport("a.csv", FileResult(), suspects=[
        Sighting(str(10000000 + n), "x", "column") for n in range(ui.PAGE_ROWS + 2)])
    many = collect_suspects([(report.name, report.suspects)])
    group = ui.result_json(RunResult(0, reports=[report], outputs=[None], suspects=many), False, Path("out"))["suspects"]["likely"]
    assert group["total"] == ui.PAGE_ROWS + 2 and len(group["items"]) == ui.PAGE_ROWS
    empty = ui.result_json(RunResult(2, error="x"), False, Path("out"))
    assert empty["readable_note"] == ""
    assert empty["suspects"] == {g: {"total": 0, "items": []} for g in ("likely", "possible_ssn", "unsure")}


# Scenario: six replacements where two SSNs share their last four digits,
# two accounts share their last three digits, and one SSN appears in two
# different formats; show_originals changes grouping for the two-format SSN.
# Protects: the row numbers group truly equal numbers together and keep
# look-alikes (same visible digits, different actual numbers) separate;
# no full number appears in the JSON output.
# A failure means the page merges different numbers or splits the same one,
# or a full account number reaches the browser in a row-number key.
def test_rows_tell_numbers_apart():
    records = [
        Replacement(kind="ssn",     original="123-45-6789", replacement="XXX-XX-XXXX", location="r1"),
        Replacement(kind="ssn",     original="234-56-6789", replacement="XXX-XX-XXXX", location="r2"),
        Replacement(kind="ssn",     original="123456789",   replacement="XXX-XX-XXXX", location="r3"),
        Replacement(kind="account", original="11122345",    replacement="*****345",    location="r4"),
        Replacement(kind="account", original="99922345",    replacement="*****345",    location="r5"),
        Replacement(kind="account", original="11122345",    replacement="*****345",    location="r6"),
    ]
    report = FileReport("a.csv", FileResult(replacements=records))
    result = RunResult(0, reports=[report], outputs=[None])

    # Masked: records 0 and 2 are the same SSN (123456789 == 123-45-6789 once
    # digits-only-zfill(9) normalises them); records 3 and 5 are the same
    # account; records 1 and 4 are look-alikes that must stay separate.
    rows_masked = [r["row"] for r in
                   ui.result_json(result, False, Path("out"))["files"][0]["replacements"]]
    assert rows_masked == [0, 1, 0, 2, 3, 2]

    # With originals shown: 123-45-6789 and 123456789 look different on screen
    # (the shown_original differs), so they get separate rows.
    rows_shown = [r["row"] for r in
                  ui.result_json(result, True, Path("out"))["files"][0]["replacements"]]
    assert rows_shown == [0, 1, 2, 3, 4, 3]

    # Neither the full SSN nor any account number appears in the JSON output.
    dumped = json.dumps(ui.result_json(result, False, Path("out")))
    for number in ("123-45-6789", "123456789", "234-56-6789", "234566789", "11122345", "99922345"):
        assert number not in dumped, number


# Scenario: three files run together — one with two suspected accounts
# (one repeated), one clean, one skipped — checking per-file readable counts.
# Protects: a repeated suspect counts once; a skipped file always has 0.
# A failure means the overview shows the wrong count for a file.
def test_readable_count_per_file(page):
    page.upload("a.csv", b"Note\nAccount 87654321\nAccount 87654321\nref 99887766\n")
    page.upload("b.csv", b"Note\nhello\n")
    page.upload("55443322.txt", b"x")
    _, data = page.run()
    files = {f["name"]: f for f in data["files"]}
    # a.csv has two distinct suspected accounts (87654321 appears twice but
    # counts once; 99887766 is a second one); both reach the run-wide list.
    assert files["a.csv"]["readable"] == 2
    # b.csv produces no suspects.
    assert files["b.csv"]["readable"] == 0
    # skipped files have no scrubbed copy, so readable stays 0.
    skipped = [f for f in data["files"] if f["status"] == "skipped"]
    assert len(skipped) == 1 and skipped[0]["readable"] == 0


# Scenario: a run with one file that has a suspected number left readable
# and a second file that fails to process entirely.
# Protects: a failed file always gets readable=0 because it has no scrubbed
# copy in which a number could be readable.
# A failure means the overview might show a non-zero readable count for a
# file the scrubber could not open.
def test_failed_file_has_zero_readable(page):
    page.upload("a.csv", b"Note\nAccount 87654321\n")
    page.upload("bad.docx", b"not a Word file")
    _, data = page.run()
    files = {f["name"]: f for f in data["files"]}
    # a.csv's suspected number reaches the run-wide list → readable is 1.
    assert files["a.csv"]["readable"] > 0
    # bad.docx failed: no copy produced, so readable must stay at the default 0.
    assert files["bad.docx"]["status"] == "failed"
    assert files["bad.docx"]["readable"] == 0


# Scenario: runs that don't say whether to show originals, with settings.ini
# saying no and then yes, and one that asks for masked numbers.
# Protects: the page shows full numbers unless a run asks for masked ones; the
# setting is only for the command line.
# A failure means the page covers up digits the user needs to recognise an
# account, or shows them after the user chose to mask them.
def test_full_numbers_by_default(page):
    text = page.settings.read_text()
    for setting, options, original, suspect in (
            ("no", {}, "123-45-6789", "44556677"),
            ("yes", {}, "123-45-6789", "44556677"),
            ("yes", {"show_originals": False}, "***-**-6789", "*****677")):
        page.settings.write_text(f"{text}\n[report]\nshow_originals = {setting}\n")
        page.new_batch()
        page.upload("clients.csv", CSV)
        status, data = page.run(**options)
        assert status == 200, data
        assert data["show_originals"] is not (options.get("show_originals") is False)
        assert data["files"][0]["replacements"][0]["original"] == original
        assert data["suspects"]["likely"]["items"][0]["number"] == suspect


# Scenario: this run's options: last-3-digits mode and show originals.
# Protects: the page's choices override settings.ini for that run only.
# A failure means the page's options are ignored.
def test_run_options(page):
    page.upload("clients.csv", CSV)
    status, data = page.run(mode="last3", show_originals=True)
    assert status == 200 and data["show_originals"] is True
    first = data["files"][0]["replacements"]
    assert first[1] == {"location": "row 2, column C (Account Number)", "kind": "account",
                        "original": "000012345", "replacement": "******345", "row": 1}
    assert read_dictionary(page.dictionary) == SAMPLE_ROWS  # a run never adds rows


# Scenario: a page run in either mode with no dictionary file.
# Protects: the page says that the dictionary is missing and that both modes
# need it; nothing is written.
# A failure means a last-3 run on the page masks nothing without a word.
@pytest.mark.parametrize("mode", ["dictionary", "last3"])
def test_run_without_dictionary(page, mode):
    page.dictionary.unlink()
    page.upload("clients.csv", CSV)
    status, data = page.run(mode=mode)
    assert status == 200 and data["exit_code"] == 2 and data["files"] == []
    assert "dictionary not found" in data["error"] and "last 3 digits" in data["error"]
    assert not page.out.exists()


# Scenario: download a run's output, and try other indexes and run IDs.
# Protects: only the latest run's outputs can be downloaded, named by that
# run's ID, with a safe file name; anything else is 404.
# A failure means the page could serve other files from the computer.
def test_download(page):
    assert page.request("GET", "/api/download/x/0")[0] == 404  # no run yet
    page.upload("Statement 123-45-6789.csv", CSV)
    page.upload("notes.txt", b"hello")
    _, data = page.run()
    run, index = data["run"], data["files"][0]["download"]
    status, headers, body = page.request("GET", f"/api/download/{run}/{index}")
    assert status == 200 and b"XXX-XX-XXXX" in body and b"123-45-6789" not in body
    assert headers["Content-Disposition"] == (
        "attachment; filename=\"Statement XXX-XX-XXXX.csv\"; filename*=UTF-8''Statement%20XXX-XX-XXXX.csv")
    assert headers["Content-Length"] == str(len(body)) and headers["X-Content-Type-Options"] == "nosniff"
    for bad in ("1", "2", "-1", "x", "..%2F..%2Fs.ini", "0/../../s.ini"):
        assert page.request("GET", f"/api/download/{run}/{bad}")[0] == 404, bad
    for bad_run in ("", "0" * 16, run + "0"):
        assert page.request("GET", f"/api/download/{bad_run}/{index}")[0] == 404, bad_run
    assert page.request("GET", f"/api/download/{index}")[0] == 404  # no run ID
    (page.out / "Statement XXX-XX-XXXX.csv").unlink()
    assert page.request("GET", f"/api/download/{run}/{index}")[0] == 404  # gone from disk


# Scenario: tab A runs, then tab B runs; tab A's download link is clicked.
# Protects: the old link gets 404 instead of tab B's scrubbed file.
# A failure means one tab downloads another tab's (other client's) file.
def test_old_download_link_refused(page):
    page.upload("tabA.csv", CSV)
    _, first = page.run()
    page.new_batch()
    page.upload("tabB.csv", CSV)
    _, second = page.run()
    assert first["run"] != second["run"]
    assert page.request("GET", f"/api/download/{first['run']}/0")[0] == 404
    status, headers, _ = page.request("GET", f"/api/download/{second['run']}/0")
    assert status == 200 and "tabB.csv" in headers["Content-Disposition"]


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
    stored = sorted(p.name for p in page.app.uploads.iterdir() if p.name != ".alive")
    assert stored == sorted(page.app.uploaded)
    for bad in (".hidden.csv", "..", "", "x" * (ui.MAX_NAME_UNITS + 1)):
        page.new_batch()  # a refusal ends its batch
        assert page.upload(bad, b"a")[0] == 400, bad
    assert not (page.root / "escape.csv").exists()


# Scenario: unit-level checks of the name helpers.
# Protects: control characters dropped, trailing dots removed, Windows
# device names made safe, lock files refused, long names (by bytes and by
# UTF-16 units) refused, and names that are the same file on macOS (case or
# accent encoding) numbered.
# A failure means odd names slip through, fail on Windows, or overwrite
# each other.
def test_name_helpers():
    assert ui.clean_upload_name("a\x1b[2Jb.csv") == "a[2Jb.csv"
    assert ui.clean_upload_name("report.csv...") == "report.csv"
    for device in ("CON.csv", "nul", "com1.tar.gz", "LPT9.xlsx", "aux", "CON .csv",
                   "COM\u00b9.csv", "lpt\u00b3", "CONIN$.csv", "conout$"):
        assert ui.clean_upload_name(device) == "_" + device
    assert ui.clean_upload_name("console.csv") == "console.csv"
    assert ui.clean_upload_name("~$book.xlsx") == ""
    assert ui.clean_upload_name("\U0001F600" * 50 + ".csv") == ""     # 204 UTF-8 bytes: too long
    fits = "\U0001F600" * 49 + ".csv"                                    # 200 UTF-8 bytes
    assert ui.clean_upload_name(fits) == fits
    assert ui.unique_name("README", ["README"]) == "README (2)"
    nfd = "Jose\u0301.csv"
    assert ui.clean_upload_name(nfd) == "Jos\u00e9.csv"
    assert ui.unique_name("Jos\u00e9.csv", [nfd]) == "Jos\u00e9 (2).csv"


# Scenario: uploads over the size, total and count limits.
# Protects: oversized files and batches are refused and nothing is kept
# (the refusal discards the batch's earlier copies too).
# A failure means one upload could fill the disk, or copies linger.
def test_upload_limits(page, monkeypatch):
    monkeypatch.setattr(ui, "MAX_FILE_BYTES", 10)
    status, data = page.upload("big.csv", b"x" * 11)
    assert status == 413 and "too large" in data["error"] and "Scrub again" in data["error"]
    monkeypatch.setattr(ui, "MAX_RUN_BYTES", 15)
    page.new_batch()
    assert page.upload("a.csv", b"x" * 10)[0] == 200
    assert page.upload("b.csv", b"x" * 10)[0] == 413
    assert page.app.uploaded == [] and page.app.uploads is None
    monkeypatch.setattr(ui, "MAX_FILES", 1)
    page.new_batch()
    assert page.upload("c.csv", b"x")[0] == 200
    assert page.upload("d.csv", b"x")[0] == 413
    assert page.app.uploaded == [] and page.app.uploads is None


# Scenario: an upload whose body is shorter than its Content-Length (the
# browser tab closed mid-upload).
# Protects: the partial file is deleted, not scrubbed later.
# A failure means half a file is treated as a whole one.
def test_upload_cut_short(page):
    connection = http.client.HTTPConnection("127.0.0.1", page.port, timeout=30)
    page.new_batch()
    connection.putrequest("POST", f"/api/upload?name=a.csv&batch={page.batch}", skip_host=True)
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
    assert page.app.uploads is None or [p.name for p in page.app.uploads.iterdir()] == [".alive"]


# Scenario: an upload or run with a missing, non-numeric, negative or
# non-ASCII Content-Length.
# Protects: refused before reading, so limits can't be bypassed (a negative
# length used to read the whole connection into memory) and no stray file
# is left.
# A failure means unbounded uploads, or a hung request.
@pytest.mark.parametrize("length", ["abc", "-1", "\u00b2", "+5"])
def test_bad_content_length(page, length):
    page.new_batch()
    for path in (f"/api/upload?name=a.csv&batch={page.batch}", "/api/run"):
        connection = http.client.HTTPConnection("127.0.0.1", page.port, timeout=30)
        connection.putrequest("POST", path, skip_host=True, skip_accept_encoding=True)
        for name, value in {"Host": f"127.0.0.1:{page.port}", ui.TOKEN_HEADER: page.app.token,
                            "Origin": f"http://127.0.0.1:{page.port}"}.items():
            connection.putheader(name, value)
        connection.putheader("Content-Length", length.encode("latin-1"))
        connection.endheaders()
        connection.send(b"x" * 1000)
        assert connection.getresponse().status == 411, path
        connection.close()
    assert page.app.uploaded == [] and page.app.uploads is None


# Scenario: a request while a run is in progress.
# Protects: one run at a time; uploads, clears and runs get 409 "busy".
# A failure means two runs could change the dictionary at once.
def test_busy(page):
    page.app.busy.acquire()
    try:
        assert page.upload("a.csv", b"x")[0] == 409
        assert page.json("POST", "/api/clear", b"")[0] == 409
        assert page.run()[0] == 409
        before = page.settings.read_bytes()
        assert page.save_settings(accounts={"mode": "last3"})[0] == 409
        assert page.settings.read_bytes() == before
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


# Scenario: the removed Quit request, sent with the right secret and origin.
# Protects: no request can stop the server; it answers 404 and keeps working.
# A failure means the page can still be shut down from the browser.
def test_quit_endpoint_gone(page):
    status, data = page.json("POST", "/api/quit", b"")
    assert status == 404 and data["error"] == "not found"
    assert page.new_batch()[0] == 200  # still accepting work
    assert page.thread.is_alive() and not page.app.stopping


# Scenario: work arrives after Ctrl+C, while the server is stopping.
# Protects: it is refused, so nothing starts that the exit would cut off.
# A failure means a run could start while the program exits.
def test_stopping_refuses_work(page):
    page.new_batch()
    page.app.stopping = True
    status, data = page.upload("a.csv", b"x")
    assert status == 409 and "stopping" in data["error"]


# Scenario: the real main() with a file uploaded and waiting, then Ctrl+C.
# Protects: main() stops the server and deletes the uploaded copies.
# A failure means copies of originals stay on disk after Ctrl+C.
def test_main_interrupt_removes_uploads(tmp_path, monkeypatch, capsys):
    settings = tmp_path / "s.ini"
    settings.write_text(f"[paths]\ndictionary = {tmp_path / 'd.xlsx'}\noutput_folder = {tmp_path / 'out'}\n"
                        "[accounts]\nmode = last3\n")
    real_serve = ui.ThreadingHTTPServer.serve_forever
    apps = []

    def serve_then_interrupt(server, *args, **kwargs):
        """Serve for real in a thread, upload a file, then raise like Ctrl+C."""
        thread = threading.Thread(target=real_serve, args=(server, 0.02), daemon=True)
        thread.start()
        try:
            helper = Page.__new__(Page)
            helper.port, helper.app, helper.batch = server.app.port, server.app, None
            assert helper.upload("clients.csv", CSV)[0] == 200
            assert uploads_in(Path(tempfile.gettempdir()))  # there is something to delete
            apps.append(server.app)
        finally:
            server.shutdown()
            thread.join(timeout=10)
        raise KeyboardInterrupt

    monkeypatch.setattr(ui.ThreadingHTTPServer, "serve_forever", serve_then_interrupt)
    assert ui.main(["--settings", str(settings), "--no-browser"]) == 0
    assert apps and apps[0].stopping and apps[0].uploads is None
    assert not uploads_in(Path(tempfile.gettempdir()))
    assert "Scrubber page stopped." in capsys.readouterr().out


# Scenario: Ctrl+C while a run holds the server.
# Protects: stop() waits for the run to finish before deleting uploads, then
# refuses new work.
# A failure means the run's files are deleted under it.
def test_stop_waits_for_run(page, capsys):
    page.upload("a.csv", b"x")
    page.app.busy.acquire()
    finished = []
    stopper = threading.Thread(target=lambda: (ui.stop(page.server), finished.append(1)))
    stopper.start()
    threading.Event().wait(0.2)
    assert not finished and page.app.uploads.exists()
    page.app.busy.release()
    stopper.join(timeout=10)
    assert finished and page.app.uploads is None and page.app.stopping
    assert "Waiting for the current run to finish" in capsys.readouterr().out


# Scenario: a second tab starts its own batch between the first tab's
# uploads (session restore, or the address opened twice).
# Protects: the first tab's later upload and run are refused (409) instead
# of silently mixing the two tabs' files.
# A failure means one tab scrubs and shows another tab's files.
def test_batches_from_two_tabs_never_mix(page):
    page.new_batch()
    tab_a = page.batch
    assert page.upload("tabA-1.csv", CSV)[0] == 200
    page.new_batch()  # tab B
    assert page.upload("tabB-1.csv", CSV)[0] == 200
    status, data = page.upload("tabA-2.csv", CSV, batch=tab_a)
    assert status == 409 and "older batch" in data["error"]
    assert page.run(batch=tab_a)[0] == 409
    status, data = page.run()
    assert [f["name"] for f in data["files"]] == ["tabB-1.csv"]


# Scenario: an extra file lands in the upload folder that isn't part of the
# batch (for example left by a failed upload).
# Protects: a run scrubs exactly the batch's files.
# A failure means files nobody chose are scrubbed and shown.
def test_run_uses_only_batch_files(page):
    page.upload("chosen.csv", CSV)
    (page.app.uploads / "stray.csv").write_bytes(CSV)
    _, data = page.run()
    assert [f["name"] for f in data["files"]] == ["chosen.csv"]
    assert not (page.out / "stray.csv").exists()


# Scenario: the batch's upload folder disappears before the run (another
# program deleted it).
# Protects: a clear message instead of an error exposing the hidden path.
# A failure means a confusing error with internal paths.
def test_missing_upload_folder(page):
    page.upload("a.csv", CSV)
    import shutil
    shutil.rmtree(page.app.uploads)
    status, data = page.run()
    assert status == 409 and "uploaded files are gone" in data["error"]
    assert ".ui-uploads-" not in data["error"]


# Scenario: something unexpected fails inside a route (here the run raises
# an error quoting a sensitive number in a path).
# Protects: the page gets a cleaned 500 message; nothing is printed with
# the raw details, and the uploads are still deleted.
# A failure means tracebacks with file names on screen, or a page that
# just says "failed to fetch".
def test_unexpected_error_is_cleaned(page, monkeypatch, capsys):
    def boom(*args, **kwargs):
        raise OSError("cannot open /x/Statement 123-45-6789.csv")

    monkeypatch.setattr(ui, "run_scrub", boom)
    page.upload("a.csv", CSV)
    status, data = page.run()
    assert status == 500 and data["error"].startswith("unexpected error: OSError")
    assert "6789" not in data["error"] and "[number]" in data["error"]
    assert "6789" not in capsys.readouterr().err
    assert page.app.uploads is None and not page.app.busy.locked()


# Scenario: a request so broken the handler itself fails outside a route.
# Protects: the server notes it without printing details.
# A failure means tracebacks (possibly with the secret) on screen.
def test_server_errors_hidden(page, capsys):
    page.server.handle_error(None, ("127.0.0.1", 1))
    err = capsys.readouterr().err
    assert "details hidden" in err and "Traceback" not in err


# Scenario: the server's socket options.
# Protects: the port can't be shared with another program (on Windows
# address reuse would let one take over the page's requests).
# A failure means a local program could intercept the page.
def test_port_not_shareable(page):
    assert ui.LocalServer.allow_reuse_address is False


# Scenario: a download index written with non-ASCII digits ("²").
# Protects: refused with 404 instead of crashing the request.
# A failure means odd requests drop the connection with a traceback.
def test_download_unicode_digit(page):
    import socket

    page.app.outputs, page.app.output_folder = [page.out / "x.csv"], page.out
    raw = (f"GET /api/download/\u00b2 HTTP/1.0\r\nHost: 127.0.0.1:{page.port}\r\n"
           f"{ui.TOKEN_HEADER}: {page.app.token}\r\n\r\n").encode("latin-1")
    with socket.create_connection(("127.0.0.1", page.port), timeout=30) as sock:
        sock.sendall(raw)
        reply = sock.recv(100)
    assert reply.startswith(b"HTTP/1.0 404")


# ---------------------------------------------------------------------------
# Start-up and clean-up
# ---------------------------------------------------------------------------

# Scenario: work folders in the output folder: a crash leftover with a
# stale .alive marker (only an hour old), one with no marker and an old
# folder time, and one another running copy keeps fresh.
# Protects: crash leftovers (which hold unscrubbed copies) are removed
# whatever their age; a folder in use is kept and reported.
# A failure means copies of originals stay in the shared output folder, or
# starting a second copy deletes the first copy's uploads.
def test_leftovers_removed(tmp_path):
    import os

    now = run_module.time.time()
    stale = now - run_module.STALE_SECONDS - 60
    up = ui.UPLOAD_PREFIX
    for name in (up + "crash", ".scrubbing-crash", up + "nomarker", up + "live"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "orig.csv").write_text("SSN 123-45-6789")
    for name in (up + "crash", ".scrubbing-crash", up + "live"):
        (tmp_path / name / ".alive").touch()
    for name in (up + "crash", ".scrubbing-crash"):
        os.utime(tmp_path / name / ".alive", (stale, stale))
    os.utime(tmp_path / (up + "nomarker"), (stale, stale))
    (tmp_path / "keep.csv").write_text("x")
    (tmp_path / (up + "file")).write_text("not a folder")
    assert ui.remove_leftovers(tmp_path) == []  # staging folders only
    assert not (tmp_path / ".scrubbing-crash").exists() and (tmp_path / (up + "crash")).exists()
    kept = ui.remove_leftovers(tmp_path, up)
    assert [p.name for p in kept] == [up + "live"]
    assert sorted(p.name for p in tmp_path.iterdir()) == sorted(
        ["keep.csv", up + "file", up + "live", "systemp"])
    assert ui.remove_leftovers(tmp_path / "missing") == []


# Scenario: a folder in use, while time passes.
# Protects: Heartbeat keeps refreshing .alive until stopped, so a long run
# or batch is never mistaken for a leftover.
# A failure means a second copy deletes a long run's files.
def test_heartbeat_refreshes(tmp_path, monkeypatch):
    import os

    monkeypatch.setattr(run_module, "HEARTBEAT_SECONDS", 0.05)
    beat = run_module.Heartbeat(tmp_path)
    marker = tmp_path / ".alive"
    os.utime(marker, (1, 1))
    for _ in range(100):
        if marker.stat().st_mtime > 1:
            break
        threading.Event().wait(0.02)
    assert marker.stat().st_mtime > 1
    beat.stop()
    os.utime(marker, (1, 1))
    threading.Event().wait(0.2)
    assert marker.stat().st_mtime == 1
    import shutil
    shutil.rmtree(tmp_path)
    beat._touch()  # folder gone: no error


# Scenario: the page's upload folder while a batch is open.
# Protects: it carries a fresh .alive marker, removed with the folder.
# A failure means another copy could treat a live batch as a leftover.
def test_upload_folder_marked_alive(page):
    page.upload("a.csv", b"x")
    folder = page.app.uploads
    assert (folder / ".alive").exists()
    assert ui.remove_leftovers(Path(tempfile.gettempdir()), ui.UPLOAD_PREFIX) == [folder]
    page.new_batch()
    assert not folder.exists()


# Scenario: start the page from the command line, then stop it (Ctrl+C).
# Protects: it prints the address and how to stop, opens the browser unless
# --no-browser, cleans up leftovers and exits 0; a bad settings file exits 2.
# A failure means the page can't be started or stopped normally.
def test_main(tmp_path, temp_folder, monkeypatch, capsys):
    settings = tmp_path / "s.ini"
    settings.write_text(f"[paths]\ndictionary = {tmp_path / 'd.xlsx'}\noutput_folder = {tmp_path / 'out'}\n"
                        "[accounts]\nmode = last3\n")
    old_upload = temp_folder / (ui.UPLOAD_PREFIX + "old")
    old_staging = tmp_path / "out" / ".scrubbing-old"
    old_staging.mkdir(parents=True)
    old_upload.mkdir()
    (temp_folder / (ui.UPLOAD_PREFIX + "recent")).mkdir()
    old = run_module.time.time() - run_module.STALE_SECONDS - 60
    import os
    for folder in (old_upload, old_staging):
        os.utime(folder, (old, old))
    opened = []
    monkeypatch.setattr(ui.webbrowser, "open", opened.append)

    def interrupt(self, *args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(ui.ThreadingHTTPServer, "serve_forever", interrupt)
    assert ui.main(["--settings", str(settings)]) == 0
    out = capsys.readouterr().out
    assert "Scrubber page: http://127.0.0.1:" in out and "stopped" in out
    assert "press Ctrl+C here to stop" in out
    assert len(opened) == 1 and opened[0].startswith("http://127.0.0.1:")
    assert not old_upload.exists() and not old_staging.exists()
    assert f"Note: {temp_folder / (ui.UPLOAD_PREFIX + 'recent')}" in out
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


# Scenario: the second upload of a batch stalls part-way until the
# connection times out.
# Protects: the whole batch is discarded (the first file's copy too), the
# lock released, and the page gets a cleaned error.
# A failure means unscrubbed copies wait on disk for a run that never
# comes, or the server stays busy forever.
def test_stalled_upload_deleted(page, monkeypatch):
    import socket

    monkeypatch.setattr(ui.Handler, "timeout", 0.3)
    page.upload("first.csv", CSV)
    head = (f"POST /api/upload?name=a.csv&batch={page.batch} HTTP/1.0\r\n"
            f"Host: 127.0.0.1:{page.port}\r\n{ui.TOKEN_HEADER}: {page.app.token}\r\n"
            f"Origin: http://127.0.0.1:{page.port}\r\nContent-Length: 1000\r\n\r\n")
    with socket.create_connection(("127.0.0.1", page.port), timeout=30) as sock:
        sock.sendall(head.encode() + b"x" * 10)  # then go quiet
        reply = sock.recv(200)
    assert reply.startswith(b"HTTP/1.0 500")
    assert not page.app.busy.locked() and page.app.uploaded == []
    assert page.app.uploads is None and not uploads_in(Path(tempfile.gettempdir()))


# Scenario: the name chosen for an upload already exists on disk although
# the batch doesn't list it (on Windows a short "8.3" name can alias
# another file).
# Protects: the file is never overwritten ("xb"); the upload fails with a
# cleaned error and the batch is discarded, so the page starts afresh.
# A failure means one upload silently replaces another.
def test_existing_name_fails_batch(page):
    page.upload("first.csv", b"keep me")
    folder = page.app.uploads
    (folder / "second.csv").write_bytes(b"other")
    status, data = page.upload("second.csv", b"new")
    assert status == 500 and "FileExistsError" in data["error"]
    assert page.app.uploads is None and not folder.exists()
    assert page.upload("third.csv", b"x")[0] == 409  # that batch is over


# Scenario: a corrupt PDF whose name holds a made-up SSN, sent through the
# page.
# Protects: the file is reported as failed with a cleaned message: the
# handler's error (which quotes the upload's path and so the original
# name) has its numbers blanked out.
# A failure means an SSN from a file name shows on the page.
def test_failed_file_message_cleaned(page):
    page.upload("bad 123-45-6789.pdf", b"not a pdf")
    status, data = page.run()
    assert status == 200 and data["exit_code"] == 1
    failed = data["files"][0]
    assert failed["status"] == "failed" and failed["download"] is None
    text = json.dumps(data)
    assert "123-45-6789" not in text and "6789" not in text


# Scenario: a batch has one file uploaded, then the next upload is refused
# before writing starts (a hidden name, too large, a lock file).
# Protects: the batch is discarded at once, so the first file's copy
# doesn't wait in the temp folder; a stale batch ID from another tab does
# NOT discard the current batch.
# A failure means unscrubbed copies stay on disk after a refused upload,
# or one tab can wipe another tab's batch.
@pytest.mark.parametrize("name, size", [(".hidden.csv", 1), ("~$book.xlsx", 1),
                                        ("big.csv", ui.MAX_FILE_BYTES + 1)])
def test_refused_upload_drops_batch(page, name, size, monkeypatch):
    page.upload("first.csv", CSV)
    folder = page.app.uploads
    batch = page.batch
    status, _, _ = page.request("POST", f"/api/upload?name={urllib.parse.quote(name)}&batch={batch}",
                                b"x" * min(size, 10), headers={"Content-Length": str(size)})
    assert status in (400, 413)
    assert page.app.uploads is None and not folder.exists()
    assert page.upload("second.csv", CSV, batch=batch)[0] == 409  # that batch is over



# Scenario: an upload arrives with an older tab's batch ID while the
# current batch has a file.
# Protects: it gets 409 and the current batch keeps its file.
# A failure means one tab can wipe another tab's chosen files.
def test_stale_batch_keeps_current(page):
    page.new_batch()
    old = page.batch
    page.new_batch()
    page.upload("current.csv", CSV)
    status, _ = page.upload("stale.csv", CSV, batch=old)
    assert status == 409 and page.app.uploaded == ["current.csv"]


# ---------------------------------------------------------------------------
# Settings tab
# ---------------------------------------------------------------------------

# Scenario: the Settings tab loads, then saves two changes.
# Protects: every setting is shown as written in the file with its default;
# a save writes the file, and the next run and /api/settings use it.
# A failure means changes made on the page are lost or not used.
def test_settings_tab_load_and_save(page):
    status, data = page.json("GET", "/api/settings/edit")
    assert status == 200 and data["problems"] == {}
    assert data["settings_file"] == str(page.settings.resolve())
    assert data["values"]["paths"]["dictionary"] == str(page.dictionary)
    assert data["values"]["accounts"]["mode"] == "dictionary"
    assert data["defaults"]["ssn"]["replacement"] == "XXX-XX-XXXX"

    status, data = page.save_settings(accounts={"mode": "last3"}, ssn={"replacement": "[SSN]"})
    assert status == 200 and data["changed"] == ["accounts.mode", "ssn.replacement"]
    assert page.json("GET", "/api/settings")[1]["mode"] == "last3"
    page.upload("a.csv", CSV)
    status, result = page.run()
    replaced = [r["replacement"] for r in result["files"][0]["replacements"]]
    assert "[SSN]" in replaced and "******345" in replaced


# Scenario: a save with bad values.
# Protects: each bad value comes back named by section.key, and the file
# is not changed.
# A failure means the page can save a file that stops every run.
def test_settings_tab_refuses_bad_values(page):
    before = page.settings.read_bytes()
    status, data = page.save_settings(accounts={"min_digits": "2", "keywords": " , "})
    assert status == 400 and "nothing was saved" in data["error"]
    assert set(data["problems"]) == {"accounts.min_digits", "accounts.keywords"}
    # The retired ID-format settings can't be set from the page any more.
    status, data = page.save_settings(accounts={"new_id_prefix": "ACC"})
    assert status == 400 and data["problems"] == {"accounts.new_id_prefix": "unknown setting"}
    status, data = page.save_settings(accounts={"min_digits": "20", "max_digits": "10"})
    assert status == 400 and "min_digits must not be larger" in data["error"]
    for body in (b"[]", b'{"values": []}', b'{"values": {"paths": "x"}}'):
        status, _ = page.json("POST", "/api/settings/save", body)
        assert status == 400
    assert page.settings.read_bytes() == before


# Scenario: the settings file is broken (a bad value, or an unknown key).
# Protects: a bad value still loads in the tab, named in "problems", so it
# can be fixed there, after which runs work again; an unreadable file gives
# a clear error.
# A failure means a broken file can only be fixed in a text editor.
def test_settings_tab_fixes_broken_file(page):
    page.settings.write_text(page.settings.read_text() + "[accounts]\nmode = fast\n")
    status, data = page.json("GET", "/api/settings/edit")
    assert status == 200 and data["values"]["accounts"]["mode"] == "fast"
    assert "accounts.mode" in data["problems"]
    assert page.json("GET", "/api/settings")[0] == 500
    assert page.save_settings(accounts={"mode": "dictionary"})[0] == 200
    assert page.json("GET", "/api/settings")[0] == 200

    page.settings.write_text(page.settings.read_text() + "max_digits = 5\n")
    status, data = page.json("GET", "/api/settings/edit")
    assert status == 200 and "min_digits must not be larger" in data["problems"][""]

    page.settings.write_text("[nope]\n")
    status, data = page.json("GET", "/api/settings/edit")
    assert status == 500 and "unknown section" in data["error"]


# Scenario: the Settings tab is open, settings.ini is edited in a text
# editor, then one other setting is saved from the page (which sends only
# that one).
# Protects: the edit made outside the page is kept.
# A failure means a word added to the account keywords is silently removed,
# and numbers after it are missed from then on.
def test_settings_save_keeps_outside_edits(page):
    page.json("GET", "/api/settings/edit")
    page.settings.write_text(page.settings.read_text() + "[ssn]\nkeywords = ssn, taxpayer\n")
    status, data = page.save_settings(report={"show_originals": "yes"})
    assert (status, data["changed"]) == (200, ["report.show_originals"])
    values = page.json("GET", "/api/settings/edit")[1]["values"]
    assert values["ssn"]["keywords"] == "ssn, taxpayer"
    assert values["report"]["show_originals"] == "yes"


# Scenario: outputs with accents, another alphabet, quotes, a backslash and
# line breaks in their names; one of them is downloaded.
# Protects: the header names the file in plain ASCII, with its extension and
# nothing that ends the quotes or the header, and then in full.
# A failure means some browsers save downloads as "0", or a file name can add
# headers of its own.
@pytest.mark.parametrize("name, plain, full", [
    ("Relev\u00e9.csv", "Relev_.csv", "Relev%C3%A9.csv"),
    ("\u0432\u044b\u043f\u0438\u0441\u043a\u0430.xlsx", "_______.xlsx", "%D0%B2%D1%8B%D0%BF%D0%B8%D1%81%D0%BA%D0%B0.xlsx"),
    ('a "b" \\c.csv', 'a \\"b\\" \\\\c.csv', "a%20%22b%22%20%5Cc.csv"),
    ("a\r\nX: 1\x7f.csv", "a__X: 1_.csv", "a%0D%0AX%3A%201%7F.csv"),
])
def test_download_name_header(name, plain, full):
    assert ui.content_disposition(name) == f"attachment; filename=\"{plain}\"; filename*=UTF-8''{full}"


# Scenario: the same, over HTTP, for a file with an accent in its name.
# Protects: the server can send the header and the browser gets both names.
# A failure means files with accents in their names can't be downloaded.
def test_download_with_an_accent(page):
    page.upload("Relev\u00e9.csv", CSV)
    _, data = page.run()
    status, headers, _ = page.request("GET", f"/api/download/{data['run']}/0")
    assert status == 200
    assert headers["Content-Disposition"] == (
        "attachment; filename=\"Relev_.csv\"; filename*=UTF-8''Relev%C3%A9.csv")


# Scenario: a clear, a good and a refused upload, a run and a settings save.
# Protects: each answer is sent when the server is free again.
# A failure means the page's next request, sent as soon as it has the answer,
# is sometimes refused as "busy".
def test_answers_are_sent_when_free(page, monkeypatch):
    sent, real = [], ui.Handler._json
    monkeypatch.setattr(ui.Handler, "_json", lambda self, status, data: (
        sent.append((status, self.app.busy.locked())), real(self, status, data))[1])
    page.upload("clients.csv", CSV)
    page.run()
    page.new_batch()
    page.upload(".hidden", CSV)
    page.save_settings(accounts={"mode": "last3"})
    # list (no busy lock) and add (busy lock released before _json) also free.
    _, list_data = page.dict_tab("list")
    page.dict_tab("add", version=list_data["version"], number="55566677")
    assert [status for status, _ in sent] == [200, 200, 200, 200, 400, 200, 200, 200]
    assert not any(locked for _, locked in sent)


# Scenario: the page asks whether an output is still there, before and after
# the file is moved away and a newer run starts.
# Protects: the answer is small and is no download; a 404 says what happened.
# A failure means the page can't warn, and an error takes the results' place.
def test_download_check(page):
    page.upload("clients.csv", CSV)
    _, data = page.run()
    path = f"/api/download/{data['run']}/0?check=1"
    status, headers, body = page.request("GET", path)
    assert (status, json.loads(body)) == (200, {"ready": True}) and "Content-Disposition" not in headers
    (page.out / "clients.csv").unlink()
    status, _, body = page.request("GET", path)
    assert status == 404 and "no longer in the output folder" in json.loads(body)["error"]


# Scenario: Ctrl+C while an answer is still being sent, by a browser that reads
# it and by one that never does.
# Protects: stop() waits for the answer, but not for ever.
# A failure means a finished run shows as a connection error, or Ctrl+C hangs.
@pytest.mark.parametrize("reads", [True, False])
def test_stop_waits_for_the_answer(page, monkeypatch, reads):
    monkeypatch.setattr(ui, "SEND_TIMEOUT_SECONDS", 10 if reads else 0.2)
    started, go_on, real = threading.Event(), threading.Event(), ui.Handler._json

    def slow(self, status, data):
        """Send the answer only when the test says so."""
        started.set()
        go_on.wait(10)
        real(self, status, data)

    monkeypatch.setattr(ui.Handler, "_json", slow)
    answers = []
    asking = threading.Thread(target=lambda: answers.append(page.json("POST", "/api/clear")))
    asking.start()
    assert started.wait(10)
    stopper = threading.Thread(target=lambda: ui.stop(page.server))
    stopper.start()
    stopper.join(timeout=0.5 if reads else 5)
    assert stopper.is_alive() == reads  # waiting, or given up
    go_on.set()
    stopper.join(timeout=10)
    assert not stopper.is_alive()
    # When stop() waited, the answer was sent before it returned. When it gave
    # up, the answer goes out afterwards, and the browser can have it a moment
    # before the server's thread counts it as sent, so wait for that.
    if reads:
        assert page.app.unsent == 0
    with page.app.sending:
        assert page.app.sending.wait_for(lambda: page.app.unsent == 0, timeout=10)
    asking.join(timeout=10)
    assert answers[0][0] == 200


# ---------------------------------------------------------------------------
# Approving and denying suspected numbers (/api/confirm)
# ---------------------------------------------------------------------------

# Position 0: an account. Position 1: 9 digits that may be an SSN, once more
# after "phone", where only an approved SSN is replaced. Position 2: a long
# number without a label.
SUSPECT_FILES = {"clients.csv": b"Account Number,Note\n44556677,234567890\n,phone 234-56-7890 x\n"
                                b",ref 99887766\n"}
ACCOUNT, SSN, LONG = 0, 1, 2
FULL = ("44556677", "234567890", "234-56-7890", "99887766")


def scrub(page, files=None, **options):
    """Send the files and scrub them, like the Scrub button; return the results.

    Numbers are masked unless the test asks for full ones.
    """
    options.setdefault("show_originals", False)
    page.new_batch()
    for name, data in (files or SUSPECT_FILES).items():
        page.upload(name, data)
    status, data = page.run(**options)
    assert status == 200
    return data


def hide_csv_files(patch):
    """Make every .csv look deleted, as when something cleans the temp folder."""
    real = Path.is_file
    patch.setattr(Path, "is_file", lambda self: self.suffix != ".csv" and real(self))


def copy_text(page, name="clients.csv"):
    """The scrubbed copy's text."""
    return (page.out / name).read_text()


@pytest.fixture
def listed(page):
    """The page after a scrub that listed ACCOUNT, SSN and LONG."""
    data = scrub(page)
    picks = {g: [i["pick"] for i in v["items"]] for g, v in data["suspects"].items()}
    assert picks == {"likely": [ACCOUNT], "possible_ssn": [SSN], "unsure": [LONG]}
    return page


# Scenario: the account is approved, the other two numbers are left alone.
# Protects: it is in the dictionary and replaced by its ID; the others are in
# neither and still listed; the uploaded copies are gone.
# A failure means approving doesn't work, or adds numbers nobody approved.
def test_confirm_account(listed):
    status, data = listed.confirm(accounts=[ACCOUNT])
    assert status == 200
    assert read_dictionary(listed.dictionary) == SAMPLE_ROWS + [("44556677", "ACCT4")]
    text = copy_text(listed)
    assert "ACCT4,234567890" in text and "44556677" not in text and "99887766" in text
    [backup] = listed.root.glob("accounts.backup-*")
    assert data["confirmed"] == {"accounts": [{"number": "*****677", "id": "ACCT4"}], "ssns": 0,
                                 "backup": backup.name, "old_copies": []}
    assert [g["total"] for g in data["suspects"].values()] == [0, 1, 1]
    assert listed.app.uploads is None and not listed.app.busy.locked()


# Scenario: an account is approved with an ID that is taken, with one that
# isn't text, then with a good one.
# Protects: the first two add nothing, scrub nothing and leave the list usable;
# the good one is saved, used in the copy and named in the answer.
# A failure means a typed ID is ignored, or a refused one costs all decisions.
def test_confirm_with_own_id(listed):
    before = copy_text(listed)
    status, data = listed.confirm(accounts=[ACCOUNT], ids=["acct-2"])
    assert status == 400 and data["error"].startswith("the ID for the number ending 677: ")
    assert listed.confirm(accounts=[ACCOUNT], ids=[5]) == (400, {"error": "bad choice"})
    assert read_dictionary(listed.dictionary) == SAMPLE_ROWS and copy_text(listed) == before
    assert listed.app.uploads is None and not listed.app.busy.locked()

    # An SSN approved in an earlier round, here without its zero.
    listed.app.last = replace(listed.app.last, ssns=frozenset({"034991122"}))
    status, data = listed.confirm(accounts=[ACCOUNT], ids=["REF-34991122"])
    assert status == 400 and "digits of an SSN you approved" in data["error"]

    status, data = listed.confirm(accounts=[ACCOUNT], ids=["SMITH-1"])
    assert status == 200 and data["confirmed"]["accounts"] == [{"number": "*****677", "id": "SMITH-1"}]
    assert read_dictionary(listed.dictionary) == SAMPLE_ROWS + [("44556677", "SMITH-1")]
    assert "SMITH-1,234567890" in copy_text(listed)


# Scenario: the 9 digits are approved as an SSN.
# Protects: they are replaced everywhere, also after "phone"; the dictionary
# isn't touched and nothing on disk holds them.
# A failure means an SSN stays readable, or is stored.
def test_confirm_ssn(listed):
    before = listed.dictionary.read_bytes()
    status, data = listed.confirm(ssns=[SSN])
    assert status == 200 and data["confirmed"]["ssns"] == 1 and data["confirmed"]["accounts"] == []
    assert copy_text(listed) == ("Account Number,Note\n44556677,XXX-XX-XXXX\n,phone XXX-XX-XXXX x\n"
                                 ",ref 99887766\n")
    assert listed.dictionary.read_bytes() == before
    assert not list(listed.root.glob("accounts.backup-*"))


# Scenario: an 8-digit number under an account heading is changed to an SSN.
# Protects: it is replaced as one and never added to the dictionary; the
# other numbers stay.
# A failure means "Change to SSN" does nothing, or saves an SSN.
def test_account_changed_to_ssn(listed):
    before = listed.dictionary.read_bytes()
    status, data = listed.confirm(ssns=[ACCOUNT])
    assert status == 200 and data["confirmed"]["ssns"] == 1 and data["confirmed"]["accounts"] == []
    assert copy_text(listed) == ("Account Number,Note\nXXX-XX-XXXX,234567890\n,phone XXX-XX-XXXX x\n"
                                 ",ref 99887766\n")
    assert listed.dictionary.read_bytes() == before


# Scenario: an SSN is approved, and an account in a second round.
# Protects: the SSN stays replaced, although only the account was sent.
# A failure means the second click writes the SSN back into the copy.
def test_confirmed_ssn_survives_the_next_round(listed):
    _, data = listed.confirm(ssns=[SSN])
    [item] = data["suspects"]["likely"]["items"]
    status, data = listed.confirm(accounts=[item["pick"]])
    assert status == 200 and data["confirmed"]["ssns"] == 0
    text = copy_text(listed)
    assert "ACCT4,XXX-XX-XXXX" in text and "phone XXX-XX-XXXX" in text


# Scenario: one number is denied while another is approved; the denial is
# taken back in the next round.
# Protects: a denied number is listed apart, isn't counted in the warning,
# and stays in the copy and out of the dictionary. "denied" is the complete
# set, so leaving it out puts the number back in its group.
# A failure means a denied number keeps coming back, or can't be undone.
def test_denied_stays_denied(listed):
    _, data = listed.confirm(ssns=[SSN], denied=[ACCOUNT])
    [denied] = data["denied"]
    assert denied["number"] == "*****677" and denied["group"] == "likely"
    assert data["suspects"]["likely"] == {"total": 0, "items": []}
    assert "likely" not in data["readable_note"]
    assert "44556677" in copy_text(listed)
    assert read_dictionary(listed.dictionary) == SAMPLE_ROWS

    [long_one] = data["suspects"]["unsure"]["items"]
    _, data = listed.confirm(accounts=[long_one["pick"]])
    assert data["denied"] == [] and data["suspects"]["likely"]["total"] == 1
    assert "1 likely account number" in data["readable_note"]


# Scenario: a plain Scrub of the same file after an approval and a denial.
# Protects: it starts afresh: both numbers are listed and undecided again.
# A failure means decisions about one file change what happens to the next.
def test_plain_scrub_forgets_decisions(listed):
    listed.confirm(ssns=[SSN], denied=[ACCOUNT])
    data = scrub(listed)
    assert data["denied"] == [] and [g["total"] for g in data["suspects"].values()] == [1, 1, 1]
    assert "234567890" in copy_text(listed)
    # Nor does the next confirm remember the SSN.
    listed.confirm(accounts=[ACCOUNT])
    assert "ACCT4,234567890" in copy_text(listed)


# Scenario: more numbers are denied than the page shows per group.
# Protects: all of them are sent, since the page sends the whole set back.
# A failure means some denied numbers come back undecided the next time.
def test_denied_are_never_cut(listed, monkeypatch):
    monkeypatch.setattr(ui, "PAGE_ROWS", 1)
    files = {"a.csv": b"Account Number\n44556677\n55667788\n66778899\n77889911\n"}
    data = scrub(listed, files)
    assert data["suspects"]["likely"]["total"] == 4 and len(data["suspects"]["likely"]["items"]) == 1
    _, data = listed.confirm(accounts=[0], denied=[1, 2, 3], files=files)
    assert len(data["denied"]) == 3 and data["suspects"]["likely"]["total"] == 0


# Scenario: the numbers also stand in the file's name; one is approved, one
# denied. The new copy gets another name, so the earlier one stays behind.
# Protects: that copy is named, and no answer holds a full number.
# A failure means a copy with the number in its name goes unnoticed, or the
# page's data shows what it should hide.
def test_confirm_answers_are_masked(page):
    files = {"stmt 44556677 ref 99887766.csv": SUSPECT_FILES["clients.csv"]}
    data = scrub(page, files)
    picks = {item["number"]: item["pick"] for g in data["suspects"].values() for item in g["items"]}
    status, data = page.confirm(accounts=[picks["*****677"]], ssns=[picks["******890"]],
                                denied=[picks["*****766"]], files=files)
    assert status == 200 and len(data["denied"]) == 1
    assert data["confirmed"]["old_copies"] == ["stmt *****677 ref *****766.csv"]
    assert (page.out / "stmt ACCT4 ref 99887766.csv").exists()
    for number in FULL:
        assert number not in readable_text(data), number
    assert not any(number in repr(page.app.last) for number in FULL)


# Scenario: the list was made with "show original numbers" on, then with it
# off, while the settings file says the opposite.
# Protects: scrubbing again keeps the checkbox's choice, whatever the settings
# file says, which is for the command line.
# A failure means the numbers are masked after the first click, or shown in
# full to someone who chose to hide them.
@pytest.mark.parametrize("show, setting, number", [(True, "no", "44556677"), (False, "yes", "*****677")])
def test_confirm_keeps_show_originals(page, show, setting, number):
    with open(page.settings, "a") as handle:
        handle.write(f"\n[report]\nshow_originals = {setting}\n")
    scrub(page, show_originals=show)
    _, data = page.confirm(accounts=[ACCOUNT])
    assert data["show_originals"] is show
    assert data["confirmed"]["accounts"] == [{"number": number, "id": "ACCT4"}]


# Scenario: one listed number is approved and another denied.
# Protects: the file's own "still readable" count leaves out both, like the
# warning above the results.
# A failure means a file's tab still warns about a number the person denied.
def test_confirm_readable_count_leaves_out_denied(page):
    before = scrub(page)["files"]
    _, data = page.confirm(accounts=[ACCOUNT], denied=[data_pick(page, "99887766")])
    assert sum(f["readable"] for f in data["files"]) == sum(f["readable"] for f in before) - 2


def data_pick(page, number):
    """The position of this number in the latest list."""
    return [s.number for s in page.app.last.suspects].index(number)


# Scenario: a request that can't be right: unknown positions, nothing
# approved, a missing list.
# Protects: 400, nothing is added, no copy is made, the uploads are deleted.
# A failure means a broken request changes the dictionary.
@pytest.mark.parametrize("choice", [
    {"accounts": [999]}, {"accounts": ["0"]}, {"ssns": [LONG + 1]}, {"denied": [ACCOUNT]},
    {}, {"accounts": [ACCOUNT], "denied": [ACCOUNT]}])
def test_confirm_refuses_bad_choices(listed, monkeypatch, choice):
    monkeypatch.setattr(ui, "run_scrub", lambda *a, **k: pytest.fail("must not scrub"))
    status, data = listed.confirm(**choice)
    assert status == 400 and data["error"] in ("bad choice", "approve at least one number")
    assert read_dictionary(listed.dictionary) == SAMPLE_ROWS and listed.app.uploads is None


# Scenario: the list on the page is no longer the latest: its run ID is old,
# missing or not even text.
# Protects: 409, nothing is added, the uploads are deleted.
# A failure means a position picks a number from another list.
@pytest.mark.parametrize("run", ["old", "", None, 5, "\ud800"])
def test_confirm_refuses_an_old_list(listed, run):
    old = listed.app.run_id
    scrub(listed)
    status, data = listed.confirm(accounts=[ACCOUNT], run=old if run == "old" else run)
    assert status == 409 and "out of date" in data["error"]
    assert read_dictionary(listed.dictionary) == SAMPLE_ROWS and listed.app.uploads is None


# Scenario: the same request is sent twice.
# Protects: the second is refused, since the first made a new list.
# A failure means a double click picks numbers from the wrong list.
def test_confirm_works_once_per_list(listed):
    run = listed.app.run_id
    assert listed.confirm(accounts=[ACCOUNT], run=run)[0] == 200
    assert listed.confirm(accounts=[ACCOUNT], run=run)[0] == 409
    assert len(read_dictionary(listed.dictionary)) == len(SAMPLE_ROWS) + 1


# Scenario: the dictionary is open in Excel; it is closed and the same
# request is sent again.
# Protects: nothing is added the first time, and the choices still work.
# A failure means everything has to be decided again after closing Excel.
def test_confirm_with_dictionary_open_in_excel(listed):
    lock = listed.root / "~$accounts.xlsx"
    lock.write_text("x")
    status, data = listed.confirm(accounts=[ACCOUNT], ssns=[SSN])
    assert status == 400 and "open in Excel" in data["error"]
    assert "234567890" in copy_text(listed) and listed.app.uploads is None
    lock.unlink()
    assert listed.confirm(accounts=[ACCOUNT], ssns=[SSN])[0] == 200
    assert "ACCT4,XXX-XX-XXXX" in copy_text(listed)


# Scenario: the accounts are saved, but then the scrub stops with an error or
# breaks with a message that quotes a number.
# Protects: the page is told that the accounts are saved and what the backup is
# called, without the number;
# sending the same request again finishes the job, without a second row.
# A failure means the person believes nothing was added, or can't go on.
@pytest.mark.parametrize("outcome, status", [
    (RunResult(ui.EXIT_NOTHING_DONE, error="disk full"), 409), (OSError("/x/44556677.csv"), 500)])
def test_scrub_fails_after_saving(listed, monkeypatch, outcome, status):
    def broken(*args, **kwargs):
        """Stands in for a scrub that can't finish."""
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    with monkeypatch.context() as patch:
        patch.setattr(ui, "run_scrub", broken)
        got, data = listed.confirm(accounts=[ACCOUNT])
    [backup] = listed.dictionary.parent.glob("*.backup-*")
    assert got == status
    assert data["error"].startswith(f"the accounts are in the dictionary (backup: {backup.name}), but ")
    assert "44556677" not in data["error"] and listed.app.uploads is None
    assert listed.confirm(accounts=[ACCOUNT])[0] == 200
    assert read_dictionary(listed.dictionary) == SAMPLE_ROWS + [("44556677", "ACCT4")]
    assert "44556677" not in copy_text(listed)


# Scenario: the first request asks to add, as an account, digits that the
# scrub replaced as an SSN elsewhere; the second approves two accounts at once.
# Protects: the first adds nothing at all; the second gives each account its
# own ID, in the list's order, and replaces both.
# A failure means an SSN gets into the dictionary, or two accounts share or
# swap their IDs.
def test_two_accounts_at_once_but_never_an_ssn(listed):
    status, data = listed.confirm(accounts=[ACCOUNT, SSN])
    assert status == 400 and "234567890" not in data["error"]
    assert read_dictionary(listed.dictionary) == SAMPLE_ROWS
    status, data = listed.confirm(accounts=[ACCOUNT, LONG])
    assert status == 200 and [a["id"] for a in data["confirmed"]["accounts"]] == ["ACCT4", "ACCT5"]
    assert read_dictionary(listed.dictionary) == SAMPLE_ROWS + [("44556677", "ACCT4"), ("99887766", "ACCT5")]
    assert "ACCT4,234567890" in copy_text(listed) and "ref ACCT5" in copy_text(listed)


# Scenario: no file arrived, or the uploaded copies vanished before the save.
# Protects: nothing is added to the dictionary.
# A failure means accounts are saved without the copies being scrubbed.
@pytest.mark.parametrize("vanish", [False, True])
def test_confirm_without_files_adds_nothing(listed, monkeypatch, vanish):
    if vanish:
        hide_csv_files(monkeypatch)
    status, data = listed.confirm(accounts=[ACCOUNT], files=None if vanish else {})
    assert (status, data["error"][:22]) == ((409, "the uploaded files are") if vanish
                                            else (400, "no files uploaded"))
    monkeypatch.undo()
    assert read_dictionary(listed.dictionary) == SAMPLE_ROWS


# Scenario: the uploaded copies vanish before a plain run.
# Protects: the batch is dropped, so the next click starts clean.
# A failure means leftovers of a broken batch stay behind.
def test_vanished_uploads_are_dropped(page, monkeypatch):
    page.upload("a.csv", CSV)
    with monkeypatch.context() as patch:
        hide_csv_files(patch)
        assert page.run()[0] == 409
    assert page.app.uploads is None and page.app.uploaded == []


# Scenario: this tab confirms with its old batch while another tab has just
# sent its files.
# Protects: 409, and the other tab's files are still there to be scrubbed.
# A failure means one tab deletes the files of the other.
@pytest.mark.parametrize("batch", ["stale", None, 7])
def test_other_tab_batch_survives_confirm(listed, batch):
    listed.new_batch()
    other = listed.batch
    listed.upload("other.csv", CSV)
    body = {"batch": batch, "run": listed.app.run_id, "accounts": [ACCOUNT], "ssns": [], "denied": []}
    assert listed.json("POST", "/api/confirm", json.dumps(body).encode())[0] == 409
    assert read_dictionary(listed.dictionary) == SAMPLE_ROWS
    status, data = listed.run(batch=other)
    assert status == 200 and data["files"][0]["name"] == "other.csv"


# Scenario: the page is stopped after a scrub.
# Protects: the list with its full numbers is dropped.
# A failure means SSNs stay in memory for longer than the page promises.
def test_stop_forgets_the_list(tmp_path):
    page = Page(tmp_path)
    scrub(page)
    assert page.app.last is not None
    # Remove an entry to put bytes in app.undo.
    _, list_data = page.dict_tab("list")
    page.dict_tab("remove", version=list_data["version"], row=2)
    assert page.app.undo is not None
    ui.stop(page.server)
    page.server.server_close()
    assert page.app.last is None
    assert page.app.undo is None


# Scenario: one PDF page with two accounts of the same length and ending, and
# a third one.
# Protects: the two rows that look the same are marked, the third isn't; with
# originals shown they can be told apart, so none is.
# A failure means approving one of two identical rows is a guess.
def test_twins_are_marked(page):
    document = pymupdf.open()
    sheet = document.new_page()
    for line, number in enumerate(("44556677", "55667677", "66778899")):
        sheet.insert_text((72, 72 + 40 * line), f"Account {number}")
    files = {"a.pdf": document.tobytes()}
    document.close()
    items = scrub(page, files)["suspects"]["likely"]["items"]
    assert [(i["number"], i["twin"]) for i in items] == [
        ("*****677", True), ("*****677", True), ("*****899", False)]
    items = scrub(page, files, show_originals=True)["suspects"]["likely"]["items"]
    assert [i["twin"] for i in items] == [False] * 3


# Scenario: a request larger than thousands of decisions could ever be.
# Protects: 413, before it is read; a list of 10,000 with the longest IDs still fits.
# A failure means a request can fill the memory, or a long list can't be sent.
def test_confirm_body_limit(listed):
    listed.new_batch()
    # Only the length is claimed: the answer comes before any of it is read.
    status, data = listed.json("POST", "/api/confirm", b"",
                               headers={"Content-Length": str(ui.MAX_CONFIRM_BYTES + 1)})
    assert status == 413 and data["error"] == "request too large"
    longest = {"accounts": list(range(10_000)), "ids": ["X" * 30] * 10_000}
    assert len(json.dumps(longest)) < ui.MAX_CONFIRM_BYTES


# Scenario: the list comes from a run that keeps the last 3 digits.
# Protects: scrubbing again does the same, and the account is still added.
# A failure means the copy suddenly shows IDs instead of masked numbers.
def test_confirm_in_last3_mode(page):
    scrub(page, mode="last3")
    assert page.confirm(accounts=[ACCOUNT])[0] == 200
    assert "*****677,234567890" in copy_text(page) and "ACCT" not in copy_text(page)
    assert ("44556677", "ACCT4") in read_dictionary(page.dictionary)


# Scenario: a nine_digits suspect (can be account or SSN) is approved as an
# account, not as an SSN.
# Protects: nine_digits numbers can be added to the dictionary; approving one
# as an account replaces it with its ID and does not trigger SSN replacement
# (XXX-XX-XXXX stays out of the copy).
# A failure means a plain 9-digit account number cannot be added to the
# dictionary from the page, or is wrongly treated as an SSN.
def test_nine_digits_approved_as_account(page):
    # A plain 9-digit number in a neutral column: no formatted SSN version,
    # so it stays nine_digits (can_be_account=True) rather than ssn_elsewhere.
    files = {"note.csv": b"Ref\n234567890\n"}
    data = scrub(page, files)
    # Exactly one suspect: nine_digits, can be account or SSN.
    items = data["suspects"]["possible_ssn"]["items"]
    assert len(items) == 1 and items[0]["account"] is True and items[0]["ssn"] is True
    pick = items[0]["pick"]
    # Approve it as an account.
    status, data2 = page.confirm(accounts=[pick], files=files)
    assert status == 200
    # It is added to the dictionary with the next ID.
    assert ("234567890", "ACCT4") in read_dictionary(page.dictionary)
    # Replaced by the ID in the copy, not by XXX-XX-XXXX.
    text = (page.out / "note.csv").read_text()
    assert "ACCT4" in text and "234567890" not in text and "XXX-XX-XXXX" not in text


# Scenario: two nine_digits numbers are approved as SSNs in two successive
# rounds of Scrub again.
# Protects: the SSN approved in round one is kept replaced in round two's
# copy; both numbers are gone from the final copy; the dictionary is never
# changed.
# A failure means the second Scrub again writes the first SSN back into the
# copy, or the second SSN is missed because the first was already confirmed.
def test_two_ssns_confirmed_across_rounds(page):
    files = {"ab.csv": b"Note\n234567890\n345678901\n"}
    # Both nine_digits numbers are listed as possible_ssn suspects.
    data = scrub(page, files)
    assert data["suspects"]["possible_ssn"]["total"] == 2
    items = data["suspects"]["possible_ssn"]["items"]
    # Approve the first SSN.
    _, data1 = page.confirm(ssns=[items[0]["pick"]], files=files)
    assert data1["confirmed"]["ssns"] == 1
    # One SSN replaced, the other still readable.
    text1 = copy_text(page, "ab.csv")
    assert text1.count("XXX-XX-XXXX") == 1
    # The second SSN is still a suspect in the new list.
    remaining = data1["suspects"]["possible_ssn"]["items"]
    assert len(remaining) == 1
    # Approve the second SSN.
    _, data2 = page.confirm(ssns=[remaining[0]["pick"]], files=files)
    assert data2["confirmed"]["ssns"] == 1
    # Both SSNs are now replaced; dictionary is unchanged.
    text2 = copy_text(page, "ab.csv")
    assert text2 == "Note\nXXX-XX-XXXX\nXXX-XX-XXXX\n"
    assert read_dictionary(page.dictionary) == SAMPLE_ROWS


# Scenario: a nine_digits SSN with a leading zero is confirmed as an SSN;
# the eight-digit form in the same file (leading zero dropped, as Excel
# stores numbers) is also replaced.
# Protects: a person's one approval covers all layouts of the same digits,
# so no form of the SSN stays readable after approval.
# A failure means the eight-digit form "34567890" stays readable after the
# nine-digit "034567890" is confirmed.
def test_ssn_with_leading_zero_replaced_in_copy(page):
    # Both forms of the same SSN: nine digits with leading zero, and eight digits.
    files = {"short.csv": b"Note\n034567890\n34567890\n"}
    data = scrub(page, files)
    # One row for both: leading zeros don't count when numbers are merged.
    assert sum(group["total"] for group in data["suspects"].values()) == 1
    ssn_items = data["suspects"]["possible_ssn"]["items"]
    assert len(ssn_items) == 1
    # Confirm as SSN.
    status, data2 = page.confirm(ssns=[ssn_items[0]["pick"]], files=files)
    assert status == 200 and data2["confirmed"]["ssns"] == 1
    # Both forms are gone from the copy.
    text = copy_text(page, "short.csv")
    assert "034567890" not in text and "34567890" not in text
    assert text.count("XXX-XX-XXXX") == 2
    assert read_dictionary(page.dictionary) == SAMPLE_ROWS


# ---------------------------------------------------------------------------
# Dictionary tab
# ---------------------------------------------------------------------------

# Scenario: list the dictionary with show_originals off (the default) and on;
# search matches one entry; no full number appears when off.
# Protects: account numbers are masked by default on the tab; show_originals
# reveals them; search works server-side.
# A failure means the tab leaks account numbers before the user asks to see them.
def test_dictionary_list_is_masked_until_asked(page):
    # --- masked by default, newest first; this is the whole answer ---
    status, data = page.dict_tab("list")
    assert status == 200
    assert len(data.pop("version")) == 16
    assert data == {
        "dictionary": str(page.dictionary.resolve()), "next_id": "ACCT4",
        "total": 3, "found": 3, "show_originals": False,
        "entries": [{"row": 4, "number": "******567", "id": "ACCT3"},
                    {"row": 3, "number": "******456", "id": "ACCT2"},
                    {"row": 2, "number": "******345", "id": "ACCT1"}]}

    # --- show_originals=True ---
    _, data = page.dict_tab("list", show_originals=True)
    assert data["show_originals"] is True
    assert data["entries"][0]["number"] == "000034567"
    assert data["entries"][2]["number"] == "000012345"

    # --- search ---
    # Searching a full number still answers with the masked one.
    _, data = page.dict_tab("list", search="000012345")
    assert (data["total"], data["found"]) == (3, 1)
    assert data["entries"] == [{"row": 2, "number": "******345", "id": "ACCT1"}]


# Scenario: add an entry, remove it, then undo the removal: the whole
# round-trip through the three write routes.
# Protects: add sets app.undo to None; remove sets it; undo clears it and
# puts the entry back; file contents match after each step.
# A failure means entries can't be managed from the tab, or undo doesn't work.
def test_dictionary_add_remove_undo(page):
    _, list_data = page.dict_tab("list")
    version = list_data["version"]

    # --- add ---
    status, add_data = page.dict_tab("add", version=version, number="55566677")
    assert status == 200
    assert add_data["id"] == "ACCT4"
    assert add_data["number"] == "*****677"  # always masked
    assert page.app.undo is None
    assert page.app.own_version is not None

    # file gained a row
    rows = read_dictionary(page.dictionary)
    assert ("55566677", "ACCT4") in rows

    # list now shows four entries
    _, list_data = page.dict_tab("list")
    assert list_data["total"] == 4 and list_data["next_id"] == "ACCT5"
    version = list_data["version"]

    # --- remove ---
    acct4_row = next(e["row"] for e in list_data["entries"] if e["id"] == "ACCT4")
    status, rem_data = page.dict_tab("remove", version=version, row=acct4_row)
    assert status == 200
    assert rem_data["id"] == "ACCT4"
    undo_token = rem_data["undo"]
    assert page.app.undo is not None
    # The removed row stays in the sheet as a blank row; leave it out here.
    real_rows = [r for r in read_dictionary(page.dictionary) if r[0] is not None]
    assert len(real_rows) == 3 and ("55566677", "ACCT4") not in real_rows

    # --- undo ---
    status, undo_data = page.dict_tab("undo", undo=undo_token)
    assert status == 200 and undo_data["id"] == "ACCT4"
    assert page.app.undo is None
    rows = read_dictionary(page.dictionary)
    assert ("55566677", "ACCT4") in rows


# Scenario: add with a version that was current when it was listed, but
# another add changed the file first; then remove with the same stale version;
# then the settings are pointed at another dictionary.
# Protects: 409 is returned; the file is not changed; app.undo stays put.
# A failure means two simultaneous edits silently overwrite each other.
def test_dictionary_change_refused_when_out_of_date(page):
    _, list_data = page.dict_tab("list")
    old_version = list_data["version"]

    # advance the file by one add
    page.dict_tab("add", version=old_version, number="55566677")
    new_version = page.dict_tab("list")[1]["version"]
    assert new_version != old_version

    # add with the stale version → 409
    status, data = page.dict_tab("add", version=old_version, number="66677788")
    assert status == 409 and "changed" in data["error"]
    rows = read_dictionary(page.dictionary)
    assert len([r for r in rows if r[0] is not None]) == 4  # unchanged

    # remove with stale version → 409
    status, data = page.dict_tab("remove", version=old_version, row=2)
    assert status == 409
    assert len([r for r in read_dictionary(page.dictionary) if r[0] is not None]) == 4

    # the settings now name another file, whose rows were never shown → 409
    other = write_dictionary(page.root / "other.xlsx", SAMPLE_ROWS)
    page.settings.write_text(f"[paths]\ndictionary = {other}\noutput_folder = {page.out}\n")
    before = page.dictionary.read_bytes(), other.read_bytes()
    assert page.dict_tab("remove", version=new_version, row=2)[0] == 409
    assert (page.dictionary.read_bytes(), other.read_bytes()) == before


# Scenario: two adds with backup on; then an external edit; then another add.
# The first add backs up (own_version was None); the second doesn't (version
# matches own_version); after the external edit the third does.
# With backup_dictionary = no, none creates a backup, until it is turned on.
# Protects: exactly one backup per "stranger's save", not one per click.
# A failure means two rapid edits leave two copies when only one was needed.
def test_dictionary_one_backup_for_several_changes(page):
    # --- backup_dictionary = yes (default) ---
    page.settings.write_text(
        f"[paths]\ndictionary = {page.dictionary}\noutput_folder = {page.out}\n"
        "[accounts]\nbackup_dictionary = yes\n"
    )
    _, list_data = page.dict_tab("list")
    v0 = list_data["version"]

    # first add: own_version is None → backup
    _, a1 = page.dict_tab("add", version=v0, number="55566677")
    assert a1["backup"] is not None

    # second add: version == own_version → no backup
    v1 = page.dict_tab("list")[1]["version"]
    _, a2 = page.dict_tab("add", version=v1, number="66677788")
    assert a2["backup"] is None

    # simulate an outside edit (another row, saved by another program)
    write_dictionary(page.dictionary, SAMPLE_ROWS + [("88899900", "ACCT9")])

    # third add after outside edit: version != own_version → backup again
    v2 = page.dict_tab("list")[1]["version"]
    _, a3 = page.dict_tab("add", version=v2, number="77788899")
    assert a3["backup"] is not None

    backups = list(page.root.glob("accounts.backup-*"))
    assert len(backups) == 2

    # --- backup_dictionary = no ---
    page2_root = page.root / "sub"
    page2_root.mkdir()
    d2 = write_dictionary(page2_root / "accounts2.xlsx", SAMPLE_ROWS)
    settings2 = page2_root / "s2.ini"
    settings2.write_text(
        f"[paths]\ndictionary = {d2}\noutput_folder = {page2_root / 'out'}\n"
        "[accounts]\nbackup_dictionary = no\n"
    )
    page.server.app.settings_path = settings2

    _, ld = page.dict_tab("list")
    assert page.dict_tab("add", version=ld["version"], number="11122233")[0] == 200
    v3 = page.dict_tab("list")[1]["version"]
    _, a4 = page.dict_tab("add", version=v3, number="22233344")
    assert a4["backup"] is None
    assert not list(page2_root.glob("accounts2.backup-*"))

    # Turned on again: the next change makes the first backup of this file.
    settings2.write_text(settings2.read_text().replace("= no", "= yes"))
    v4 = page.dict_tab("list")[1]["version"]
    _, a5 = page.dict_tab("add", version=v4, number="33344455")
    assert a5["backup"] is not None

    # restore settings for page tear-down
    page.server.app.settings_path = page.settings


# Scenario: a request arrives for add, remove or undo while a run holds
# the busy lock; list goes through freely.
# Protects: writes are serialised; list stays available during a run.
# A failure means two edits can run at once, or the tab goes dark during scrub.
def test_dictionary_busy(page):
    page.app.busy.acquire()
    try:
        # writes are refused while busy
        _, ld = page.dict_tab("list")  # list goes through (no busy lock)
        assert ld["total"] == 3
        assert page.dict_tab("add", version=ld["version"], number="55566677")[0] == 409
        assert page.dict_tab("remove", version=ld["version"], row=2)[0] == 409
        assert page.dict_tab("undo", undo="any")[0] == 409
    finally:
        page.app.busy.release()


# Scenario: the dictionary file is gone, has one number with two IDs, or is
# open in Excel; then the settings are broken.
# Protects: missing file → 400; bad settings → 500; messages use clean(),
# so a row number won't be blanked by safe_error().
# A failure means a missing dictionary crashes the tab, or a row number
# disappears from the message.
def test_dictionary_problems_are_shown(page):
    _, list_data = page.dict_tab("list")
    good_version = list_data["version"]

    # missing dictionary file
    page.dictionary.unlink()
    status, data = page.dict_tab("add", version=good_version, number="55566677")
    assert status == 400 and "accounts.xlsx" in data["error"]

    # one number with two IDs: the reason, without the number
    write_dictionary(page.dictionary, SAMPLE_ROWS + [("12345", "ACCT7")])
    status, data = page.dict_tab("list")
    assert status == 400 and "345" in data["error"] and "12345" not in data["error"]

    # open in Excel
    write_dictionary(page.dictionary, SAMPLE_ROWS)
    lock = page.dictionary.with_name("~$accounts.xlsx")
    lock.write_text("")
    status, data = page.dict_tab("list")
    assert status == 400 and "open in Excel" in data["error"]
    lock.unlink()

    # break the settings
    page.settings.write_text("[nope]\n")
    status, data = page.dict_tab("add", version=good_version, number="55566677")
    assert status == 500 and "settings problem" in data["error"]

    # list also gives 500 on broken settings
    status, data = page.dict_tab("list")
    assert status == 500 and "settings problem" in data["error"]


# Scenario: requests with wrong types or values for each dictionary route.
# Protects: 400 for type errors, 409 for a wrong
# undo token; app.undo is not cleared by a failed undo.
# A failure means bad input crashes the server or silently does nothing.
def test_dictionary_bad_requests(page):
    # list: search isn't text → 400
    status, data = page.dict_tab("list", search=5)
    assert status == 400 and "bad options" in data["error"]

    # list: search too long → 400
    status, data = page.dict_tab("list", search="x" * (ui.MAX_SEARCH + 1))
    assert status == 400 and "bad options" in data["error"]

    # list: show_originals not a bool → 400
    status, data = page.dict_tab("list", show_originals=5)
    assert status == 400 and "bad options" in data["error"]

    # remove: row is True (bool, not int) → 400
    _, ld = page.dict_tab("list")
    status, data = page.dict_tab("remove", version=ld["version"], row=True)
    assert status == 400 and "bad choice" in data["error"]

    # undo with no pending undo → 409
    status, data = page.dict_tab("undo", undo="any-token")
    assert status == 409 and "can't be undone" in data["error"]

    # undo with wrong token does not clear app.undo
    page.dict_tab("remove", version=ld["version"], row=2)
    assert page.app.undo is not None
    for wrong in ("wrong-token", None, 5, "\ud800"):
        status, data = page.dict_tab("undo", undo=wrong)
        assert status == 409 and "can't be undone" in data["error"], repr(wrong)
    assert page.app.undo is not None  # kept so the person can retry


# Scenario: the dictionary has more entries than PAGE_ROWS.
# Protects: found and total show the real count; entries is capped at PAGE_ROWS.
# A failure means extra entries are hidden in silence.
def test_dictionary_long_list(page):
    # make a dictionary larger than PAGE_ROWS
    rows = [(f"{n:09d}", f"ACCT{n + 1}") for n in range(ui.PAGE_ROWS + 1)]
    write_dictionary(page.dictionary, rows)
    _, data = page.dict_tab("list")
    assert data["total"] == ui.PAGE_ROWS + 1
    assert data["found"] == ui.PAGE_ROWS + 1
    assert len(data["entries"]) == ui.PAGE_ROWS


# Scenario: add digits that were approved as an SSN on the Scrub tab.
# Protects: the tab refuses them so an SSN never enters the dictionary.
# A failure means an SSN gets stored and replaced with an account ID.
def test_dictionary_add_refuses_an_approved_ssn(listed):
    # Approve "234567890" (position SSN) as an SSN; app.last.ssns now holds it.
    status, _ = listed.confirm(ssns=[SSN])
    assert status == 200
    assert "234567890" in listed.app.last.ssns

    _, list_data = listed.dict_tab("list")
    status, data = listed.dict_tab("add", version=list_data["version"],
                                     number="234567890")
    assert status == 400 and "approved as an SSN" in data["error"]
    assert "234567890" not in data["error"]


# Scenario: scrub, add the suspected account on the tab, then confirm it;
# the same ID is used and no second row appears. Then remove the account,
# scrub again, and confirm: the removed ID is retired (not reused).
# Protects: the tab and the Scrub tab agree on IDs; removing an account
# retires its sequence number.
# A failure means the tab and Scrub tab create duplicate rows, or the removed
# ID comes back.
def test_confirm_after_dictionary_change(page):
    # Scrub with ACCOUNT suspect ("44556677").
    scrub(page, SUSPECT_FILES)

    # --- add via tab; confirm uses same ID, no duplicate row ---
    _, list_data = page.dict_tab("list")
    page.dict_tab("add", version=list_data["version"], number="44556677")
    rows_before = read_dictionary(page.dictionary)
    assert ("44556677", "ACCT4") in rows_before

    status, cdata = page.confirm(accounts=[ACCOUNT])
    assert status == 200
    rows_after = read_dictionary(page.dictionary)
    assert rows_after == rows_before  # no second row for "44556677"
    assert "ACCT4" in copy_text(page) and "44556677" not in copy_text(page)

    # --- remove ACCT4; next confirm retires its ID ---
    _, list_data = page.dict_tab("list")
    acct4_row = next(e["row"] for e in list_data["entries"] if e["id"] == "ACCT4")
    page.dict_tab("remove", version=list_data["version"], row=acct4_row)
    assert all(r[1] != "ACCT4" for r in read_dictionary(page.dictionary))

    # Scrub again: "44556677" reappears as a suspect.
    scrub(page, SUSPECT_FILES)
    status, cdata = page.confirm(accounts=[ACCOUNT])
    assert status == 200
    rows_final = read_dictionary(page.dictionary)
    # ACCT4 is retired; the new confirm assigns ACCT5.
    assert any(r == ("44556677", "ACCT5") for r in rows_final)
    assert all(r[1] != "ACCT4" for r in rows_final)


# Scenario: a scrub replaced an account; it is then removed on the Dictionary
# tab, and another listed number is approved with Scrub again.
# Protects: the new copies follow the dictionary as it is now.
# A failure means Scrub again works from an old dictionary, so the copies
# hold an ID that the dictionary no longer explains.
def test_scrub_again_follows_a_removal(page):
    files = {"clients.csv": b"Account Number\n000012345\n44556677\n"}
    scrub(page, files)
    assert "ACCT1" in copy_text(page)
    version = page.dict_tab("list")[1]["version"]
    assert page.dict_tab("remove", version=version, row=2)[0] == 200
    assert page.confirm(files=files, accounts=[0])[0] == 200
    assert copy_text(page).split() == ["Account", "Number", "000012345", "ACCT4"]


# Scenario: the Settings tab is pointed at files that can't be the dictionary:
# none there, a wrong header, not a workbook, a number with two IDs, open in Excel.
# Protects: the reason is given at the field, without a full number, and
# nothing is saved, not even another setting sent along.
# A failure means a wrong path is saved and every later run stops.
@pytest.mark.parametrize("make, reason", [
    (lambda p: None, "not found"),
    (lambda p: write_dictionary(p, SAMPLE_ROWS, headers=("Account Number", "Code")),
     "needs columns 'Account Number' and 'Account ID'"),
    (lambda p: p.write_text("Account Number,Account ID\n"), "cannot open dictionary"),
    (lambda p: write_dictionary(p, SAMPLE_ROWS + [("12345", "ACCT7")]), "345"),
    (lambda p: (write_dictionary(p, SAMPLE_ROWS), p.with_name("~$other.xlsx").write_text("")),
     "open in Excel"),
], ids=["missing", "header", "not-a-workbook", "two-ids", "open"])
def test_unusable_dictionary_is_not_saved(page, make, reason):
    make(page.root / "other.xlsx")
    before = page.settings.read_bytes()
    status, data = page.save_settings(paths={"dictionary": "other.xlsx"}, accounts={"mode": "last3"})
    assert status == 400 and list(data["problems"]) == ["paths.dictionary"]
    assert reason in data["problems"]["paths.dictionary"]
    assert "12345" not in json.dumps(data)
    assert page.settings.read_bytes() == before


# Scenario: an account is removed, then another, good dictionary is saved in
# the settings by a relative path.
# Protects: the Dictionary tab lists the new file, and the old file's Undo ends.
# A failure means the tab shows or changes the dictionary used before.
def test_new_dictionary_is_loaded(page):
    version = page.dict_tab("list")[1]["version"]
    undo = page.dict_tab("remove", version=version, row=2)[1]["undo"]
    other = write_dictionary(page.root / "other.xlsx", [("00077788", "ACCT8")])
    status, data = page.save_settings(paths={"dictionary": "other.xlsx"})
    assert (status, data) == (200, {"changed": ["paths.dictionary"], "accounts": 1})
    listed = page.dict_tab("list")[1]
    assert listed["dictionary"] == str(other.resolve())
    assert [e["id"] for e in listed["entries"]] == ["ACCT8"] and listed["next_id"] == "ACCT9"
    before = page.dictionary.read_bytes(), other.read_bytes()
    assert page.dict_tab("undo", undo=undo)[0] == 409
    assert (page.dictionary.read_bytes(), other.read_bytes()) == before


# Scenario: the dictionary in use is missing, and another setting is saved.
# Protects: only a changed dictionary path is checked.
# A failure means a missing dictionary blocks every other setting.
def test_other_settings_save_without_a_dictionary(page):
    page.dictionary.unlink()
    status, data = page.save_settings(paths={"dictionary": str(page.dictionary)},
                                      accounts={"mode": "last3"})
    assert (status, data) == (200, {"changed": ["accounts.mode"]})


# Scenario: the dictionary is externally changed between the remove and the
# undo (e.g. another person edits it in Excel and saves).
# Protects: undo refuses when the file changed since the remove,
# because putting back the bytes captured at remove time would overwrite the
# external changes. The file keeps the other program's rows.
# A failure means undo silently corrupts the dictionary by ignoring concurrent
# changes.
def test_dictionary_undo_refused_after_external_change(page):
    # Remove an account to get a valid undo token.
    _, list_data = page.dict_tab("list")
    version = list_data["version"]
    _, rem_data = page.dict_tab("remove", version=version, row=2)
    assert page.app.undo is not None
    undo_token = rem_data["undo"]

    # Another program saves the file with one more row.
    write_dictionary(page.dictionary, SAMPLE_ROWS + [("99988877", "ACCT9")])
    outside = page.dictionary.read_bytes()

    # Undo must refuse because the file's stamp no longer matches what was
    # captured at remove time.  restore() raises DictionaryError in this case
    # (not OutOfDate), so the HTTP status is 400 and the error message says
    # "changed since".
    status, data = page.dict_tab("undo", undo=undo_token)
    assert status == 400, f"expected 400 but got {status}: {data}"
    assert "changed since" in data["error"]
    assert page.dictionary.read_bytes() == outside


# Scenario: two browser tabs send a change for the same list at the same moment,
# several times over.
# Protects: exactly one of them is saved; the other is told to look again.
# A failure means one change silently overwrites the other, or two accounts get
# the same ID.
def test_two_changes_at_once_save_one(page):
    for turn in range(5):
        version = page.dict_tab("list")[1]["version"]
        start, answers = threading.Barrier(2), []

        def add(number):
            """Wait for the other thread, then send the add."""
            start.wait(timeout=10)
            answers.append(page.dict_tab("add", version=version, number=number)[0])

        threads = [threading.Thread(target=add, args=(f"5556667{turn}{n}",)) for n in (1, 2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
        assert sorted(answers) == [200, 409]
    rows = read_dictionary(page.dictionary)
    assert len(rows) == len(SAMPLE_ROWS) + 5
    assert len({account_id for _, account_id in rows}) == len(rows)
