"""
WHAT IS UNDER TEST
    The local page's own files in scrubber/ui_static/ (HTML, CSS, script).

HOW IT WORKS
    Reads the files as text and checks rules that keep the page offline and
    safe: nothing loaded from the internet, no inline script (the server's
    Content-Security-Policy would block it anyway), and server text shown
    only as plain text. How the page behaves in a browser is checked by
    test_browser.py, which needs a browser and runs in its own CI job.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from scrubber.detectors import LETTERED_POLICIES
from scrubber.settings import VALID_MODES, setting_defaults

STATIC = Path(__file__).resolve().parent.parent / "scrubber" / "ui_static"
FILES = ["index.html", "app.css", "app.js"]


def text(name: str) -> str:
    """The contents of one page file."""
    return (STATIC / name).read_text(encoding="utf-8")


# Scenario: scan each page file for outside addresses.
# Protects: the page loads nothing from the internet (no fonts, scripts,
# pictures or links to other sites).
# A failure means opening the page could contact another server.
@pytest.mark.parametrize("name", FILES)
def test_no_outside_addresses(name):
    assert not re.search(r"(https?:)?//[a-z0-9.-]+\.[a-z]{2,}", text(name), re.IGNORECASE)
    assert "@import" not in text(name) and "url(" not in text(name)


# Scenario: the HTML's script and style tags.
# Protects: all script comes from app.js and all style from app.css, both
# linked with the secret; there is no inline script or event-handler
# attribute.
# A failure means the page breaks under its own security policy, or
# script could be injected.
def test_no_inline_script():
    html = text("index.html")
    assert re.findall(r"<script\b[^>]*>", html) == ['<script src="/app.js?t={{TOKEN}}">']
    assert '<link rel="stylesheet" href="/app.css?t={{TOKEN}}">' in html
    assert not re.search(r"\son[a-z]+\s*=", html, re.IGNORECASE)
    assert "<style" not in html and "style=" not in html


# Scenario: how the script puts server text on the page.
# Protects: only textContent is used (never innerHTML or similar), so a
# file name like <img onerror=...> shows as text instead of running.
# A failure means a crafted file name could run script in the page.
def test_script_uses_text_only():
    js = text("app.js")
    for risky in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(",
                  "new Function"):
        assert risky not in js, risky


# Scenario: every request the script makes.
# Protects: each one goes to the page's own server with the secret header.
# A failure means a request would be refused, or sent somewhere else.
def test_script_requests_use_secret():
    js = text("app.js")
    assert 'headers = Object.assign({ "X-Scrubber-Token": token }' in js
    assert js.count("fetch(") == 1  # every request goes through api()
    assert re.findall(r'api\("(/api/[a-z/]+)', js) == ["/api/settings", "/api/clear", "/api/run",
                                                        "/api/confirm", "/api/settings/edit",
                                                        "/api/settings/save", "/api/dictionary/list",
                                                        "/api/dictionary/add", "/api/dictionary/remove",
                                                        "/api/dictionary/undo"]
    assert "`/api/upload?name=${encodeURIComponent(files[i].name)}&batch=${encodeURIComponent(batch)}`" in js
    # Download links name their run, so an older tab's link gets 404.
    assert "`/api/download/${encodeURIComponent(run)}/${file.download}?t=${encodeURIComponent(token)}`" in js


# Scenario: what the Settings tab sends when Save is clicked.
# Protects: only fields changed on the page are sent, and the file is read
# again when the tab opens with nothing unsaved.
# A failure means saving one setting puts the page's older copy of all the
# others back over edits made to settings.ini in a text editor.
def test_settings_tab_sends_only_changes():
    js = text("app.js")
    assert "JSON.stringify({ values: changedValues() })" in js
    assert 'if (name === "settings" && changedCount() === 0) loadEdit(true);' in js


# Scenario: the page's places for the warning and the list, and the script
# that fills them.
# Protects: the warning is an alert, hidden while empty; an earlier run's
# warning and list are cleared before anything else is shown; the list has a
# table with number, type, place and decision, and counts what it leaves out.
# A failure means the page doesn't show what is still readable, or shows an
# earlier run's.
def test_page_shows_suspects():
    html, js = text("index.html"), text("app.js")
    order = [html.index(part) for part in (
        'id="run-error"', '<div id="confirmed" role="status"', '<p id="readable" class="error" role="alert" hidden></p>',
        'id="result-view"', 'id="files-overview"', 'id="suspects"', 'id="results"')]
    assert order == sorted(order)
    # The warning is above the tab container so it stays visible on every tab.
    assert html.index('id="readable"') < html.index('id="result-view"')
    show = js[js.index("function showResults"):js.index("function renderFile")]
    # Everything old goes first: when a run starts, before anything can fail,
    # and when its results arrive.
    clear = js[js.index("function clearResults"):js.index("function showResults")]
    assert '$("readable").hidden = true;' in clear
    assert '["confirmed", "files-overview", "suspects", "results", "summary", "result-tabs"]' in clear
    run = js[js.index("async function scrub()"):js.index("function clearResults")]
    assert run.index("clearResults();") < run.index("limitProblem(chosen)")
    assert show.index("clearResults();") < show.index("if (result.error)")
    assert show.index('$("readable").hidden = !result.readable_note;') < show.index("if (result.error)")
    assert '["Number", "Type", "Where", "Decision"]' in show and "more, also still readable" in show
    assert "Nothing changes until you click Scrub again." in show
    assert ".review" not in text("app.css") and "file.review" not in js


# Scenario: where the script gets a row's first decision, and what it sends.
# Protects: a row starts undecided unless the server says it was denied; only
# positions are sent, and only after the files.
# A failure means a number is approved that nobody clicked, or a number
# leaves the page.
def test_page_decides_nothing_by_itself():
    js = text("app.js")
    assert re.findall(r"suspectRow\(item, group, oneFile, (.*?)\)\)", js) == ["null", '"denied"']
    assert js.count("entry.decision = ") == 1  # only in decide(), which a click calls
    confirm = js[js.index("async function confirmDecisions"):js.index("function showConfirmed")]
    assert confirm.index("sendFiles(lastFiles") < confirm.index('"/api/confirm"')
    assert ".map((r) => r.item.pick)" in confirm and "item.number" not in confirm


# Scenario: the download link the script makes.
# Protects: it gives no file name of its own, so the browser takes the real one
# from the server.
# A failure means a copy is saved under the masked name shown on the page.
def test_download_named_by_the_server():
    # Not even an empty name: the WebKit test build on Windows then took the end
    # of the address, "0".
    assert not re.search(r"\.download\s*=[^=]|setAttribute\(.download", text("app.js"))


# Scenario: scan each page file for the removed Quit button and its script.
# Protects: the page offers no control the server doesn't have; Ctrl+C in
# the terminal is the way to stop.
# A failure means the page shows a button that does nothing, or its script
# stops at a missing element and Scrub no longer works.
@pytest.mark.parametrize("name", FILES)
def test_no_quit_on_page(name):
    assert "quit" not in text(name).lower()


# Scenario: the script groups replacements by the row number the server assigned.
# Protects: the page shows one table row per distinct number, using the server's
# row number rather than the visible digits (which can be the same for two
# different numbers); look-alike labels are present, and no place is left out.
# A failure means repeated replacements appear as separate rows, two different
# numbers are merged, or only some of a number's places are shown.
def test_page_groups_by_the_servers_row():
    js = text("app.js")
    render = js[js.index("function renderReplacements"):js.index("function renderFile")]
    assert "r.row" in render
    assert '["Original", "Replaced with", "Type", "Times", "Where"]' in render
    assert "Look-alikes are different numbers" in render
    places = js[js.index("function placesCell"):js.index("function renderReplacements")]
    assert "all.join" in places and "slice" not in places


# Scenario: the script's part that draws the Overview's table of files.
# Protects: it has every column, puts problem files first, and is emptied with
# the other results before a new run.
# A failure means a failed file is easy to miss, or an old table stays.
def test_overview_lists_every_file():
    js = text("app.js")
    overview = js[js.index("function renderOverview"):js.index("function setUpResultTabs")]
    assert '["File", "Status", "SSNs", "Accounts", "Still readable", "Warnings", "Copy"]' in overview
    assert "problemRank(a.file) - problemRank(b.file)" in overview
    clear = js[js.index("function clearResults"):js.index("function showResults")]
    assert '"files-overview"' in clear


# Scenario: the script's parts that show per-file readable numbers: in the
# file panel and in the tab note.
# Protects: when a file has readable numbers, its own section says so and
# points to where the suspect list is; the tab note also counts them.
# A failure means a user opening a file's tab sees no sign that some numbers
# in its scrubbed copy are still readable, and nothing points to the Overview.
def test_render_file_readable_hint():
    js = text("app.js")
    # renderFile ends just before checkDownload.
    render = js[js.index("function renderFile"):js.index("async function checkDownload")]
    assert "file.readable" in render
    assert '"on the Overview tab"' in render
    assert '"above"' in render
    # tabNote also shows the readable count on the tab strip.
    note = js[js.index("function tabNote"):js.index("function problemRank")]
    assert "file.readable" in note
    assert "still readable" in note


# Scenario: compare the Settings tab's list of fields with every setting the
# program knows, and each choice field's options with the allowed values.
# Protects: a setting added to settings.py is also added to the page, with
# every value it can have.
# A failure means a setting can't be changed on the page, and a bad value for
# it in the file is reported there with no field to fix it in.
def test_settings_tab_has_every_setting():
    js = text("app.js")
    fields = js[js.index("const FIELDS = ["):js.index("const YES")]
    shown = re.findall(r'section: "(\w+)", key: "(\w+)"', fields)
    known = [(section, key) for section, keys in setting_defaults().items() for key in keys]
    assert sorted(shown) == sorted(known)
    for key, allowed in (("mode", VALID_MODES), ("with_letters", LETTERED_POLICIES)):
        entry = fields[fields.index(f'key: "{key}"'):]
        options = entry[entry.index("options: ["):entry.index("]],")]
        assert tuple(re.findall(r'\["(\w+)", "', options)) == allowed, key


# Scenario: the Dictionary tab's Show checkbox starts unticked, and the
# search term is sent in the request body, not in the URL.
# Protects: account numbers are hidden on first view, and the search never
# appears in a URL that could be logged or shared.
# A failure means full numbers are exposed before the user asks to see them,
# or the search leaks into request logs.
def test_dictionary_tab_is_masked_at_first():
    html, js = text("index.html"), text("app.js")
    # The Show checkbox has no "checked" attribute, so it starts unticked, and
    # the browser may not restore an earlier tick when the page is reloaded.
    box = re.search(r'<input[^>]*id="dict-show"[^>]*>', html).group()
    assert "checked" not in box and 'autocomplete="off"' in box
    # The search and show flag go in the JSON body, not in the URL.
    load = js[js.index("async function loadDictionary"):js.index("function renderEntries")]
    assert 'body: JSON.stringify' in load
    assert 'show_originals' in load and 'search' in load


# Scenario: what Remove sends to the server when the user clicks its button.
# Protects: account numbers never travel in a URL or a log line; only the
# version and the Excel row number are sent, never the account number itself.
# A failure means an account number could appear in a request log.
def test_dictionary_sends_rows_not_numbers():
    js = text("app.js")
    # Find the stringify call for the remove route and check its keys.
    section = js[js.index('"/api/dictionary/remove"'):js.index('"/api/dictionary/undo"')]
    stringify = section[section.index("JSON.stringify"):section.index("JSON.stringify") + 80]
    assert "row" in stringify and "version" in stringify
    assert "number" not in stringify


# Scenario: the messages after Add and Remove, which stay on screen.
# Protects: they only ever hold the masked number, so unticking "Show full
# account numbers" really hides every number.
# A failure means a full number stays readable in a message after it was hidden.
def test_dictionary_messages_are_masked():
    js = text("app.js")
    add = js[js.index("async function addAccount"):js.index("function removeAccount")]
    assert "show_originals" not in add
    remove = js[js.index("function removeAccount"):js.index("function undoRemoval")]
    assert remove.count("entry.number") == 1 and "masked(entry.number)" in remove
