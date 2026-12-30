"""
WHAT IS UNDER TEST
    The local page in real browsers, used the way a person does: choose
    files, scrub, download, change settings with the keyboard, then stop the
    page with Ctrl+C. It replaces the manual release checks for the page on
    Windows and in a second browser.

HOW IT WORKS
    * Playwright drives the browsers named in SCRUBBER_BROWSERS, separated by
      commas: chrome or msedge (the installed browser), chromium, firefox or
      webkit (the engine behind Safari; downloaded by Playwright).
    * Without SCRUBBER_BROWSERS every test here is skipped, so the normal
      suite needs neither Playwright nor a browser. With it set, a missing
      Playwright or browser is a failure, never a silent skip.
    * The page is the real program in its own process with the network
      blocked (Page and build_corpus in test_end_to_end.py). Each test gets a
      blank browser profile. All numbers are made up.
"""

from __future__ import annotations

import os
import re
import signal
import subprocess
import sys

import docx
import openpyxl
import pymupdf
import pytest

from tests.conftest import read_dictionary, write_dictionary
from tests.test_end_to_end import START_PAGE, Page, build_corpus, everything_in, leaks

BROWSERS = [b.strip() for b in os.environ.get("SCRUBBER_BROWSERS", "").split(",") if b.strip()]
pytestmark = pytest.mark.skipif(not BROWSERS, reason="SCRUBBER_BROWSERS names no browser")

# Run in a helper process on Windows: join the page's console window and
# press Ctrl+C there. The helper ignores it for itself.
PRESS_CTRL_C = """
import ctypes, sys, time
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
kernel32.FreeConsole()
if not kernel32.AttachConsole(int(sys.argv[1])):
    sys.exit(f"can't join the console: {ctypes.get_last_error()}")
kernel32.SetConsoleCtrlHandler(None, True)
if not kernel32.GenerateConsoleCtrlEvent(0, 0):
    sys.exit(f"can't press Ctrl+C: {ctypes.get_last_error()}")
time.sleep(1)
"""


def press_ctrl_c(server: Page) -> None:
    """Press Ctrl+C in the page's own terminal."""
    if sys.platform == "win32":
        subprocess.run([sys.executable, "-c", PRESS_CTRL_C, str(server.process.pid)],
                       check=True, timeout=30)
    else:
        server.process.send_signal(signal.SIGINT)


@pytest.fixture(scope="module", params=BROWSERS)
def browser(request):
    """One running browser per name in SCRUBBER_BROWSERS."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        if request.param in ("chrome", "msedge"):
            running = playwright.chromium.launch(channel=request.param)
        else:
            running = getattr(playwright, request.param).launch()
        yield running
        running.close()


@pytest.fixture
def corpus(tmp_path):
    """The made-up files, with a Windows-style settings file full of comments."""
    made = build_corpus(tmp_path)
    (made.root / "settings.ini").write_bytes(
        b"# my notes\r\n[paths]\r\ndictionary = accounts.xlsx\r\noutput_folder = out\r\n\r\n"
        b"[accounts]\r\nmode = dictionary  # the usual\r\nwith_letters = review\r\n")
    return made


@pytest.fixture
def server(corpus):
    """The real page server, in its own console window on Windows."""
    if sys.platform == "win32":
        running = Page(corpus, start=("-m", "scrubber.ui"), flags=subprocess.CREATE_NEW_CONSOLE)
    else:
        running = Page(corpus, start=("-c", START_PAGE))
    yield running
    running.stop()


@pytest.fixture
def tab(browser, server):
    """The page open in a blank profile; tab.problems collects script errors."""
    context = browser.new_context(accept_downloads=True)
    opened = context.new_page()
    opened.problems, opened.addresses = [], []
    opened.on("pageerror", lambda error: opened.problems.append(str(error)))
    opened.on("console", lambda m: opened.problems.append(f"{m.text} {m.location['url']}")
              if m.type == "error" else None)
    opened.on("request", lambda r: opened.addresses.append(r.url))
    opened.goto(server.url)
    yield opened
    context.close()


def mask_numbers(tab):
    """Untick "Show original numbers", once the settings are on the page.

    They add lines above the box as they arrive, which moves it: a click at
    that very moment lands beside it (seen in Firefox and WebKit).
    """
    tab.locator("#supported", has_text="Supported:").wait_for()
    tab.uncheck("#show")


# Scenario: add one file of each type, remove one and add it back, scrub,
# download every result, then press Ctrl+C in the page's terminal with the
# browser still open.
# Protects: the whole job works in this browser; downloads are the saved
# files and hold no planted number; the page says what is still readable,
# shows masked numbers only when the box is unticked, asks nothing of any other address and has no
# Quit button; Ctrl+C stops it and leaves no uploaded copies or work folders.
# A failure means the page doesn't work for people using this browser, or
# leaves sensitive copies behind.
def test_scrub_download_and_stop(corpus, server, tab):
    files = sorted(p for p in corpus.inputs.iterdir() if p.is_file())
    tab.locator("#s-dictionary", has_text="accounts.xlsx").wait_for()
    assert tab.locator("#scrub").is_disabled()
    tab.set_input_files("#picker", files)
    tab.locator("#chosen button").first.click()
    assert tab.locator("#chosen li").count() == len(files) - 1
    tab.set_input_files("#picker", files)  # only the removed one is added again
    assert tab.locator("#chosen li").count() == len(files)

    mask_numbers(tab)
    tab.click("#scrub")
    tab.locator("#progress", has_text="Done.").wait_for(timeout=60_000)
    assert tab.locator("#results .status.ok").count() == len(files)
    # What is still readable is said in an alert and listed in a table.
    assert "left unchanged" in tab.locator("#readable").inner_text()
    assert tab.locator("#suspects td.num").count() > 0
    assert leaks(tab.content(), corpus.sensitive) == []
    assert "quit" not in tab.locator("body").inner_text().lower()

    links = tab.locator("#results a")
    assert links.count() == len(files)
    folder = corpus.root / "downloaded"
    folder.mkdir()
    for n in range(links.count()):
        # Switch to this file's tab so its download link is visible.
        tab.click(f"#result-tab-{n + 1}")
        with tab.expect_download() as waiting:
            links.nth(n).click()
        saved = folder / waiting.value.suggested_filename
        waiting.value.save_as(saved)
        assert saved.read_bytes() == (corpus.out / saved.name).read_bytes()
        assert leaks(everything_in(saved), corpus.sensitive) == [], saved.name

    # Browsers ask for an icon by themselves, without the secret, so the
    # server refuses it. Anything else is a real problem.
    assert [p for p in tab.problems if not p.endswith("/favicon.ico")] == []
    here = f"http://{server.host}:{server.port}/"
    assert [a for a in tab.addresses if not a.startswith((here, "blob:", "data:"))] == []

    press_ctrl_c(server)
    assert server.process.wait(timeout=60) == 0
    assert "Scrubber page stopped." in "".join(iter(lambda: server.lines.get(timeout=5), None))
    assert not list((corpus.root / "tmp").glob("document-scrubber-uploads-*"))
    assert not list(corpus.out.glob(".scrubbing-*"))


# Scenario: a run lists suspected numbers, then the next one can't even start
# because the page's program doesn't answer.
# Protects: the earlier warning, list and results are gone, only the error shows.
# A failure means an old warning or list is taken for the new run's.
def test_old_results_go_when_a_run_fails(corpus, server, tab):
    source = corpus.root / "listed.csv"
    source.write_text("Note\nAccount 87654321\n")
    # A second file so the successful run creates tabs to clear later.
    extra = corpus.root / "extra.csv"
    extra.write_text("Note\nhello\n")
    for _ in range(2):
        tab.set_input_files("#picker", [source, extra])
        tab.click("#scrub")
        tab.locator("#suspects td.num").first.wait_for(timeout=60_000)
        assert "likely account number" in tab.locator("#readable").inner_text()
        tab.route("**/api/clear*", lambda route: route.abort())
        tab.set_input_files("#picker", source)
        tab.click("#scrub")
        tab.locator("#run-error").wait_for()
        assert tab.locator("#readable").is_hidden() and tab.locator("#suspects td").count() == 0
        assert tab.locator("#results *").count() == 0 and tab.locator("#summary").inner_text() == ""
        # Tabs from the successful run must be gone too.
        assert tab.locator("#result-tabs").is_hidden()
        tab.unroute("**/api/clear*")
        tab.locator("#chosen button").first.click()


# Scenario: the settings take a while to arrive, when the page opens and again
# after a save, and a file is chosen meanwhile.
# Protects: Scrub can't be clicked until they are there; then the run works,
# with the saved mode.
# A failure means a quick click stops with a script error, or scrubs with the
# mode from before the save.
def test_scrub_waits_for_the_settings(corpus, server, tab):
    source = corpus.root / "listed.csv"
    source.write_text("Note\nAccount 87654321\nAccount 000012345\n")
    waiting = []
    tab.route("**/api/settings", lambda route: waiting.append(route))
    tab.reload(wait_until="commit")
    for mode in ("dictionary", "last3"):
        while not waiting:
            tab.wait_for_timeout(20)
        tab.set_input_files("#picker", source)
        assert tab.locator("#chosen li").count() == 1 and tab.locator("#scrub").is_disabled()
        waiting.pop().continue_()
        tab.click("#scrub")
        tab.locator("#progress", has_text="Done.").wait_for(timeout=60_000)
        assert tab.locator("#suspects td.num").count() == 1
        assert ("******345" in (corpus.out / "listed.csv").read_text()) == (mode == "last3")
        if mode == "dictionary":
            tab.click("#tab-settings")
            tab.select_option("#set-accounts-mode", "last3")
            tab.click("#edit-save")
            tab.locator("#edit-status", has_text="Saved 1 change.").wait_for()
            tab.click("#tab-scrub")
    tab.unroute("**/api/settings")


# Scenario: Save is clicked, and the answers after it take a while.
# Protects: from that click until the Scrub tab has the new settings, Scrub
# can't be clicked.
# A failure means a run right after a save still uses the old mode.
def test_scrub_waits_from_the_click_on_save(corpus, server, tab):
    tab.set_input_files("#picker", corpus.inputs / "clients.csv")
    tab.locator("#scrub:enabled").wait_for()
    tab.click("#tab-settings")
    tab.select_option("#set-accounts-mode", "last3")
    held = []
    tab.route("**/api/settings*", lambda route: held.append(route))
    tab.route("**/api/settings/*", lambda route: held.append(route))
    tab.click("#edit-save")
    for step in ("save", "edit", "settings"):
        while not held:
            tab.wait_for_timeout(20)
        assert held[0].request.url.split("?")[0].endswith(step)
        assert tab.locator("#scrub").is_disabled(), step
        held.pop().continue_()
    tab.click("#tab-scrub")
    tab.locator("#scrub:enabled").wait_for()
    assert tab.locator('input[name="mode"][value="last3"]').is_checked()
    tab.unroute("**/api/settings*")
    tab.unroute("**/api/settings/*")


# Scenario: an output is moved away, then its download link is clicked; then it
# is put back and the link clicked again.
# Protects: the results stay on the page with a message beside the link, and the
# download works again afterwards, twice.
# A failure means an error page takes the place of the results.
def test_failed_download_keeps_the_page(corpus, server, tab):
    tab.set_input_files("#picker", corpus.inputs / "clients.csv")
    tab.click("#scrub")
    tab.locator("#progress", has_text="Done.").wait_for(timeout=60_000)
    output, away = corpus.out / "clients.csv", corpus.root / "away.csv"
    output.replace(away)
    link, problem = tab.locator("#results a"), tab.locator("#results .error")
    link.click()
    problem.filter(has_text="no longer in the output folder").wait_for()
    assert tab.url == server.url and link.is_visible()
    away.replace(output)
    for _ in range(2):
        with tab.expect_download() as waiting:
            link.click()
        assert waiting.value.suggested_filename == "clients.csv"
        assert problem.is_hidden()


# Scenario: open Settings with the arrow key, type a bad value and press
# Enter, correct it, change the mode, press Enter again, then scrub.
# Protects: the bad value is refused at its own field, which gets the focus;
# the save changes only that line and keeps comments and Windows line ends;
# the next run uses the new value.
# A failure means settings can't be changed in this browser or from the
# keyboard, or saving damages settings.ini.
def test_settings_by_keyboard(corpus, server, tab):
    before = (corpus.root / "settings.ini").read_bytes()
    tab.focus("#tab-scrub")
    tab.keyboard.press("ArrowRight")
    tab.keyboard.press("ArrowRight")
    shortest = tab.locator("#set-accounts-min_digits")
    shortest.wait_for()
    shortest.fill("2")
    tab.press("#set-accounts-max_digits", "Enter")  # saved from another field
    message = tab.locator("#set-accounts-min_digits-error")
    message.filter(has_text="between 4 and 30").wait_for()
    assert tab.evaluate("document.activeElement.id") == "set-accounts-min_digits"
    assert shortest.get_attribute("aria-invalid") == "true"
    assert (corpus.root / "settings.ini").read_bytes() == before

    tab.select_option("#set-accounts-mode", "last3")
    shortest.fill("6")
    shortest.press("Enter")
    tab.locator("#edit-status", has_text="Saved 1 change.").wait_for()
    assert (corpus.root / "settings.ini").read_bytes() == before.replace(
        b"mode = dictionary  # the usual", b"mode = last3  # the usual")

    tab.focus("#tab-settings")
    tab.keyboard.press("ArrowLeft")
    tab.keyboard.press("ArrowLeft")
    tab.set_input_files("#picker", corpus.inputs / "clients.csv")
    tab.click("#scrub")
    tab.locator("#progress", has_text="Done.").wait_for(timeout=60_000)
    assert re.search(r"\*{3,}\d{3}", (corpus.out / "clients.csv").read_text(encoding="utf-8"))


# Scenario: the Dictionary tab is opened, searched, unmasked, then masked again.
# Protects: it lists the accounts masked until the box is ticked, finds one by
# its full number, and shows no error or Try again when nothing is wrong.
# A failure means the tab shows full numbers unasked, the search finds nothing,
# or the page looks broken when it isn't.
def test_dictionary_list(corpus, server, tab):
    accounts = read_dictionary(corpus.root / "accounts.xlsx")
    number, account_id = accounts[0]
    cells = tab.locator("#dict-entries td.num")
    tab.click("#tab-dictionary")
    tab.locator("#dict-count", has_text=f"{len(accounts)} account").wait_for()
    assert cells.count() == len(accounts)
    assert all(re.fullmatch(r"\*+\w{3}", shown) for shown in cells.all_inner_texts())
    assert not tab.locator("#dict-retry").is_visible()
    assert not tab.locator("#dict-load-error").is_visible()

    tab.fill("#dict-search", number)
    tab.locator("#dict-count", has_text=f"1 of {len(accounts)}").wait_for()
    assert tab.locator("#dict-entries tr").nth(1).locator("td").all_inner_texts()[1] == account_id
    assert number not in cells.all_inner_texts()
    tab.check("#dict-show")
    tab.locator("#dict-entries td.num", has_text=number).wait_for()
    tab.uncheck("#dict-show")
    tab.locator("#dict-entries td.num", has_text="***").wait_for()
    assert number not in cells.all_inner_texts()
    assert [p for p in tab.problems if not p.endswith("/favicon.ico")] == []
    # What was searched for is never part of an address.
    assert not any(number in address for address in tab.addresses)


# Scenario: the Dictionary tab is opened by keyboard; a new account is added
# (checked by status text, row order and the Excel file), a duplicate is refused
# with the typed text kept, Remove moves focus to Undo, then the tab is left and
# returned; Undo still works; with Show ticked, add and remove leave the full
# number out of every message, and after unticking Show it is nowhere in the
# page's text.
# Protects: keyboard navigation reaches the tab; Add shows a masked status and
# puts the new row on top; duplicates keep the typed text and show an error;
# Remove focuses the Undo button; Undo survives switching to another tab;
# full numbers never leak into messages or the page body.
# A failure means a keyboard user can't add or remove accounts, or the page
# exposes a full account number in a status message or the visible body text.
def test_dictionary_tab(corpus, server, tab):
    accounts = read_dictionary(corpus.root / "accounts.xlsx")
    n_initial = len(accounts)
    next_id = f"ACCT{n_initial + 1}"
    next_id2 = f"ACCT{n_initial + 2}"
    new_number = "55566677890"
    new_number2 = "44455566677"

    # Open the Dictionary tab from the keyboard (Scrub -> Dictionary).
    tab.focus("#tab-scrub")
    tab.keyboard.press("ArrowRight")
    tab.locator("#dict-count", has_text=f"{n_initial} account").wait_for()

    # Add a new account; status shows the masked number and the new ID.
    tab.fill("#dict-number", new_number)
    tab.keyboard.press("Enter")
    tab.locator("#dict-status p", has_text=f"is {next_id}").wait_for()
    assert new_number not in tab.locator("#dict-status p").inner_text()

    # Count increases; the new row is on top of the list.
    tab.locator("#dict-count", has_text=f"{n_initial + 1} account").wait_for()
    assert tab.locator("#dict-entries tr").nth(1).locator("td").nth(1).inner_text() == next_id

    # The row is in the Excel file on disk.
    file_rows = [(r[0], r[1]) for r in read_dictionary(corpus.root / "accounts.xlsx") if r[0] is not None]
    assert (new_number, next_id) in file_rows

    # Duplicate add: error appears and the typed text stays in the input.
    tab.fill("#dict-number", new_number)
    tab.keyboard.press("Enter")
    tab.locator("#dict-error", has_text="already in the dictionary").wait_for()
    assert tab.locator("#dict-number").input_value() == new_number

    # Remove the new row with the keyboard; focus goes to the Undo button. The
    # button is there a moment before the focus, so wait for the focus itself.
    tab.locator("#dict-entries tr").nth(1).locator("button", has_text="Remove").press("Enter")
    tab.locator("#dict-undo:focus").wait_for()
    assert new_number not in tab.locator("#dict-status p").inner_text()

    # Switch to Settings and back; Undo is still present and works.
    tab.click("#tab-settings")
    tab.click("#tab-dictionary")
    tab.locator("#dict-status button", has_text="Undo").wait_for()
    tab.wait_for_timeout(PAUSE)  # guard: tooSoon() blocks a click within 400ms of a decision
    tab.press("#dict-undo", "Enter")
    tab.locator("#dict-status p", has_text="Put back").wait_for()
    tab.locator("#dict-count", has_text=f"{n_initial + 1} account").wait_for()
    tab.wait_for_timeout(PAUSE)  # guard: tooSoon() resets on every decision; Remove is blocked within 400ms of Undo

    # With Show ticked: add then remove a second account; messages stay masked.
    tab.check("#dict-show")
    tab.fill("#dict-number", new_number2)
    tab.keyboard.press("Enter")
    tab.locator("#dict-status p", has_text=f"is {next_id2}").wait_for()
    assert new_number2 not in tab.locator("#dict-status p").inner_text()
    tab.locator("#dict-entries tr").nth(1).locator("button", has_text="Remove").click()
    tab.locator("#dict-status button", has_text="Undo").wait_for()
    assert new_number2 not in tab.locator("#dict-status p").inner_text()

    # Untick Show; the full number is nowhere in the page's text.
    tab.uncheck("#dict-show")
    # new_number is still in the list (put back by Undo) and was visible as full
    # text when Show was on; this waits for the reload to mask it.
    tab.locator("#dict-entries td.num", has_text=new_number).wait_for(state="hidden")
    assert new_number2 not in tab.locator("body").inner_text()

    # The duplicate-add path returns 400; that is expected here.
    assert [p for p in tab.problems
            if not p.endswith("/favicon.ico")
            and "/api/dictionary/add" not in p] == []


# Scenario: the Remove button of a row is double-clicked; then a slower second
# click lands on the next row's button, once the list was redrawn. The page's
# clock is held still for that one, so the test doesn't depend on speed.
# Protects: each time only one account is removed from the list and the Excel
# file, and a later click works again.
# A failure means a double click removes two accounts or misses the removal.
def test_double_click_removes_one_account(corpus, server, tab):
    accounts_before = len(read_dictionary(corpus.root / "accounts.xlsx"))
    tab.click("#tab-dictionary")
    tab.locator("#dict-count", has_text=f"{accounts_before} account").wait_for()

    tab.locator("#dict-entries tr").nth(1).locator("button", has_text="Remove").dblclick()
    tab.locator("#dict-status button", has_text="Undo").wait_for()
    tab.locator("#dict-count", has_text=f"{accounts_before - 1} account").wait_for()

    def saved():
        """How many accounts the Excel file holds now."""
        return len([r for r in read_dictionary(corpus.root / "accounts.xlsx") if r[0] is not None])

    assert saved() == accounts_before - 1

    # An hour later, so the clicks above no longer count.
    now = tab.evaluate("performance.now() + 3600000")
    tab.evaluate("now => { performance.now = () => now; }", now)
    first = tab.locator("#dict-entries button").first
    first.click()
    tab.locator("#dict-undo:focus").wait_for()
    tab.locator("#dict-count", has_text=f"{accounts_before - 2} account").wait_for()
    first.click()  # 0 ms later on the page's clock: ignored
    tab.evaluate("now => { performance.now = () => now + 400; }", now)
    # A search asks the server too, so a removal it let through would show here.
    tab.fill("#dict-search", "ACCT")
    tab.locator("#dict-count", has_text=f"{accounts_before - 2} of {accounts_before - 2} account").wait_for()
    assert saved() == accounts_before - 2
    first.click()
    tab.locator("#dict-count", has_text=f"{accounts_before - 3} of {accounts_before - 3} account").wait_for()

    assert [p for p in tab.problems if not p.endswith("/favicon.ico")] == []


# Scenario: the Excel lock file exists when the Dictionary tab is opened, then
# the lock is removed and Try again is clicked.
# Protects: a locked dictionary gives a readable error with a Try again button;
# removing the lock and clicking Try again loads the list normally.
# A failure means the tab stays broken after the lock is gone, or gives no
# message when the dictionary is locked.
def test_dictionary_recovers_from_an_error(corpus, server, tab):
    # Create the Excel lock file before opening the tab, so the first load fails.
    lock = corpus.root / "~$accounts.xlsx"
    lock.touch()

    tab.click("#tab-dictionary")
    tab.locator("#dict-load-error", has_text="close it and try again").wait_for()
    assert tab.locator("#dict-retry").is_visible()

    # Remove the lock and retry; the list loads.
    lock.unlink()
    tab.click("#dict-retry")
    tab.locator("#dict-count", has_text="account").wait_for()

    # The first list request returns 400 (lock file present); that is expected here.
    assert [p for p in tab.problems
            if not p.endswith("/favicon.ico")
            and "/api/dictionary/list" not in p] == []


# Scenario: after a removal and a search on the Dictionary tab, the settings are
# pointed at a workbook with a wrong header, then at a good one.
# Protects: the wrong one is refused at its field; the good one's accounts are
# listed, with nothing left of the old one: no message, Undo or search.
# A failure means the tab mixes two dictionaries, or a wrong file is accepted.
def test_change_the_dictionary(corpus, server, tab):
    write_dictionary(corpus.root / "wrong.xlsx", [("00077788", "X1")], headers=("Account Number", "Code"))
    write_dictionary(corpus.root / "new.xlsx", [("00077788", "ACCT8"), ("00088899", "ACCT9")])
    tab.click("#tab-dictionary")
    tab.locator("#dict-entries button").first.click()
    tab.locator("#dict-undo").wait_for()
    tab.fill("#dict-search", "ACCT1")
    tab.locator("#dict-count", has_text=" of ").wait_for()

    tab.click("#tab-settings")
    field = tab.locator("#set-paths-dictionary")
    field.fill("wrong.xlsx")
    tab.click("#edit-save")
    tab.locator("#set-paths-dictionary-error", has_text="needs columns 'Account Number'").wait_for()
    assert b"dictionary = accounts.xlsx" in (corpus.root / "settings.ini").read_bytes()
    field.fill("new.xlsx")
    tab.click("#edit-save")
    tab.locator("#edit-status", has_text="The dictionary lists 2 accounts.").wait_for()

    tab.click("#tab-dictionary")
    tab.locator("#dict-count", has_text=re.compile("^2 accounts$")).wait_for()
    assert tab.locator("#dict-file").inner_text().endswith("new.xlsx")
    assert tab.locator("#dict-entries td:nth-child(2)").all_inner_texts() == ["ACCT9", "ACCT8"]
    assert tab.locator("#dict-status").inner_text() == "" and tab.locator("#dict-undo").count() == 0
    assert tab.input_value("#dict-search") == ""


# Scenario: an account is added with an ID of the person's own, then another with
# the same ID in lower case; then the first is removed.
# Protects: the typed ID is used; a refusal keeps both fields and the place of
# the person who pressed Enter in the ID field; the message after the removal
# doesn't promise what only holds for ACCT IDs.
# A failure means the ID is lost or replaced by ACCT, or the page tells the
# person something untrue.
def test_add_with_own_id(corpus, server, tab):
    tab.click("#tab-dictionary")
    tab.locator("#dict-hint", has_text="Leave the ID empty to get ACCT").wait_for()
    tab.fill("#dict-number", "55566677890")
    tab.fill("#dict-id", "SMITH-1")
    tab.keyboard.press("Enter")
    tab.locator("#dict-status p", has_text="is SMITH-1.").wait_for()
    tab.locator("#dict-number:focus").wait_for()
    assert tab.input_value("#dict-number") == "" and tab.input_value("#dict-id") == ""
    assert ("55566677890", "SMITH-1") in read_dictionary(corpus.root / "accounts.xlsx")

    tab.fill("#dict-number", "44455566677")
    tab.fill("#dict-id", "smith1")
    tab.keyboard.press("Enter")
    tab.locator("#dict-error", has_text="another account already has the ID SMITH-1").wait_for()
    tab.locator("#dict-add:enabled").wait_for()
    assert tab.input_value("#dict-number") == "44455566677"
    assert tab.locator("#dict-id:focus").input_value() == "smith1"

    tab.locator("#dict-entries button").first.click()
    tab.locator("#dict-status", has_text="Don't give its ID to another account").wait_for()


# Scenario: an account is removed, and the list takes a while to load again;
# meanwhile the person clicks into the search box and types two words.
# Protects: the focus stays in the search box, so all of the text arrives there.
# A failure means the focus jumps to Undo while typing: letters get lost, and a
# space presses Undo and brings the removed account back.
def test_typing_after_a_removal_keeps_the_focus(corpus, server, tab):
    tab.click("#tab-dictionary")
    remove = tab.locator("#dict-entries button").first
    remove.wait_for()
    held, holding = [], True
    tab.route("**/api/dictionary/list",
              lambda route: held.append(route) if holding else route.continue_())
    with tab.expect_request("**/api/dictionary/list"):
        remove.click()
    tab.locator("#dict-undo").wait_for()
    after_removal = read_dictionary(corpus.root / "accounts.xlsx")
    tab.click("#dict-search")
    tab.keyboard.type("AC")

    # Let the held list through; its Remove buttons work again when it is done.
    holding = False
    for route in held:
        route.continue_()
    tab.locator("#dict-entries button:enabled").first.wait_for()
    tab.keyboard.type("CT 1")

    assert tab.input_value("#dict-search") == "ACCT 1"
    assert tab.locator("#dict-undo").count() == 1
    assert read_dictionary(corpus.root / "accounts.xlsx") == after_removal


# Scenario: a CSV with one SSN repeated seven times then another SSN once;
# both share their last four digits. Run as the page opens, then masked.
# Protects: the results table has one row per distinct number (not one per
# occurrence), numbers are in full until the box is unticked, the Times cell
# counts how often each was replaced, masked look-alikes are labelled, and every place is
# listed without a click.
# A failure means repeated replacements appear as separate rows, two
# different numbers are merged into one row, or a place is left out.
def test_repeats_become_one_row(corpus, server, tab):
    source = corpus.root / "repeats.csv"
    rows = "\n".join(f"row{n},123-45-6789" for n in range(1, 8))
    source.write_text(f"Name,SSN\n{rows}\nrow8,234-56-6789\n")
    # The page opens with full numbers chosen, though settings.ini says masked.
    assert tab.locator("#show").is_checked()
    tab.set_input_files("#picker", source)
    tab.click("#scrub")
    tab.locator("#progress", has_text="Done.").wait_for(timeout=60_000)
    assert tab.locator("#results td.num:first-child").all_inner_texts() == ["123-45-6789", "234-56-6789"]
    mask_numbers(tab)
    tab.set_input_files("#picker", source)
    tab.click("#scrub")
    # "Done." is still there from the first run, so wait for what only this one has.
    tab.locator("#results td", has_text="look-alike").first.wait_for(timeout=60_000)
    # One header row plus two data rows (one per distinct SSN).
    assert tab.locator("#results table tr").count() == 3
    table_rows = tab.locator("#results table tr")
    # First SSN replaced 7 times; second replaced once.  Times is column index 3.
    assert table_rows.nth(1).locator("td").nth(3).inner_text() == "7"
    assert table_rows.nth(2).locator("td").nth(3).inner_text() == "1"
    # Both SSNs mask to the same visible digits; each is labelled as a look-alike.
    for n in (1, 2):
        cell_text = table_rows.nth(n).locator("td").first.inner_text()
        assert "***-**-6789" in cell_text, n
        assert "look-alike" in cell_text, n
    # All seven places are there at once: rows 2 to 8 of the CSV.
    assert table_rows.nth(1).locator("td").last.inner_text() == "; ".join(
        f"row {n}, column B (SSN)" for n in range(2, 9))
    # One file: no tab strip (tabs only appear for multi-file runs).
    assert tab.locator("#result-tabs").is_hidden()


# Scenario: the settings file gets a bad value while the page is open.
# Protects: the Settings tab opens, names the bad value at its field, and
# saving a good one repairs the file.
# A failure means a typo in settings.ini can't be fixed from the page.
def test_broken_settings_file_is_repaired(corpus, server, tab):
    path = corpus.root / "settings.ini"
    good = path.read_bytes()
    path.write_bytes(good.replace(b"with_letters = review", b"with_letters = sometimes"))
    tab.click("#tab-settings")
    tab.locator("#set-accounts-with_letters-error", has_text="must be one of").wait_for()
    tab.select_option("#set-accounts-with_letters", "review")
    tab.click("#edit-save")
    tab.locator("#edit-status", has_text="Saved 1 change.").wait_for()
    assert path.read_bytes() == good


# ---------------------------------------------------------------------------
# Approving, changing and denying suspected numbers
# ---------------------------------------------------------------------------

LISTED = "Note\nAccount 87654321\nAccount 234567890\n345678901\nref 99887766\n"
PAUSE = 450  # ms; the page ignores a second click in the list within 400


def show_list(corpus, tab, text=LISTED):
    """Scrub a file with four suspected numbers, so the page lists them (masked)."""
    source = corpus.root / "listed.csv"
    source.write_text(text)
    mask_numbers(tab)
    tab.set_input_files("#picker", source)
    tab.click("#scrub")
    tab.locator(".suspects").wait_for(timeout=60_000)
    return source


def row_of(tab, ending):
    """The row of the number that ends with these digits."""
    return tab.locator(".suspects tr", has=tab.locator("td.num", has_text=ending))


def names_in(row):
    """The texts of a row's buttons."""
    return row.locator("button").all_inner_texts()


def focused(tab):
    """What the focused element is called, for people and screen readers alike."""
    return tab.evaluate("document.activeElement.getAttribute('aria-label') || document.activeElement.textContent")


# Scenario: decide every listed number with the keyboard, taking one decision
# back, then scrub again.
# Protects: nothing is decided in advance; each button does what it says and
# the focus stays in its row; Undo is there after Deny too; the main button
# counts the decisions; afterwards the page names the new ID, the copy and dictionary match, and the
# denied number is folded away but still there.
# A failure means numbers can't be approved in this browser or without a
# mouse, or another number is added than the one chosen.
def test_decide_on_the_page(corpus, server, tab):
    show_list(corpus, tab)
    again = tab.locator(".suspects button.primary")
    assert again.inner_text() == "Scrub again" and again.is_disabled()
    assert tab.get_by_role("button", name="Undo").count() == 0 and tab.locator(".denied").is_hidden()
    assert names_in(row_of(tab, "321")) == ["Approve", "Change to SSN", "Deny"]
    assert names_in(row_of(tab, "890")) == ["Approve", "Change to SSN", "Deny"]
    assert names_in(row_of(tab, "901")) == ["Approve", "Change to account", "Deny"]

    def press(ending, name):
        """Press Enter on a row's button."""
        tab.wait_for_timeout(PAUSE)
        row_of(tab, ending).locator("button", has_text=name).press("Enter")

    press("321", "Approve")
    assert focused(tab) == "Undo *****321, row 2, column A (Note)"
    assert again.inner_text() == "Scrub again: add 1 account" and again.is_enabled()
    press("321", "Undo")
    assert focused(tab) == "Approve *****321, row 2, column A (Note), as an account"
    assert again.is_disabled()
    # Beside the button there is nothing to see; screen readers hear the click.
    spoken = tab.locator(".suspects .actions [role=status]")
    assert spoken.text_content() == "*****321: undecided."
    assert spoken.bounding_box()["width"] <= 1 and spoken.bounding_box()["height"] <= 1
    press("321", "Approve")
    press("890", "Change to SSN")
    assert "Will be hidden as an SSN" in row_of(tab, "890").inner_text()
    press("901", "Deny")
    # It stays where it was, with Undo in reach, until Scrub again.
    assert "Denied, stays readable" in row_of(tab, "901").inner_text() and names_in(row_of(tab, "901")) == ["Undo"]
    assert focused(tab) == "Undo ******901, row 4, column A (Note)"
    assert tab.locator("h4", has_text="Possible SSNs (1)").is_visible() and tab.locator(".denied").is_hidden()
    press("901", "Undo")
    assert names_in(row_of(tab, "901")) == ["Approve", "Change to account", "Deny"]
    press("901", "Deny")
    assert again.inner_text() == "Scrub again: add 1 account, hide 1 SSN"

    before = read_dictionary(corpus.root / "accounts.xlsx")
    again.press("Enter")
    said = tab.locator("#confirmed")
    said.locator("p").first.wait_for(timeout=60_000)
    [(number, new_id)] = read_dictionary(corpus.root / "accounts.xlsx")[len(before):]
    assert number == "87654321" and f"*****321 is {new_id}." in said.inner_text()
    assert "1 SSN replaced" in said.inner_text()
    assert (corpus.out / "listed.csv").read_text() == (
        f"Note\nAccount {new_id}\nAccount XXX-XX-XXXX\n345678901\nref 99887766\n")
    assert tab.evaluate("document.activeElement.id") == "confirmed"

    # The denied one is still denied, now folded away, and can be taken back.
    assert row_of(tab, "901").is_hidden() and tab.locator("h4", has_text="Possible SSNs").is_hidden()
    assert tab.locator(".denied summary").first.inner_text() == "Denied (1): still readable in the copies"
    tab.click(".denied summary")
    tab.wait_for_timeout(PAUSE)  # scrubbing again can take less than that
    row_of(tab, "901").locator("button", has_text="Undo").click()
    assert tab.locator("h4", has_text="Possible SSNs (1)").is_visible()
    assert names_in(row_of(tab, "901")) == ["Approve", "Change to account", "Deny"]
    assert tab.locator(".denied").is_hidden()
    assert leaks(tab.content(), ["87654321", "234-56-7890", "345-67-8901", "99887766"]) == []
    assert [p for p in tab.problems if not p.endswith("/favicon.ico")] == []


# Scenario: two accounts are approved with IDs typed in their rows. One ID is
# refused; after Undo and Approve it is still there, and is corrected.
# Protects: each ID goes to its own number; a refusal says which number it is
# about and keeps both decisions and both IDs; the fields fit a narrow screen.
# A failure means IDs are swapped between accounts, or everything has to be
# typed again after a mistake.
def test_own_ids_on_the_scrub_tab(corpus, server, tab):
    show_list(corpus, tab)
    before = read_dictionary(corpus.root / "accounts.xlsx")
    row_of(tab, "901").locator("button", has_text="Change to account").click()
    tab.wait_for_timeout(PAUSE)
    assert tab.locator(".suspects input").count() == 1
    row_of(tab, "321").locator("button", has_text="Approve").click()
    tab.keyboard.press("Tab")  # from Undo to the ID field
    tab.keyboard.type("ACCT1")
    row_of(tab, "901").locator("input").fill(" LEE-1 ")
    again = tab.locator(".suspects button.primary")
    again.click()
    tab.locator(".suspects .error", has_text="the ID for the number ending 321").wait_for(timeout=60_000)
    assert read_dictionary(corpus.root / "accounts.xlsx") == before
    assert again.inner_text() == "Scrub again: add 2 accounts"
    # The ID fields fit on a phone-size screen too, without scrolling sideways.
    size = tab.viewport_size
    tab.set_viewport_size({"width": 380, "height": 760})
    assert tab.evaluate("[...document.querySelectorAll('.suspects table')]"
                        ".every((t) => t.getBoundingClientRect().right <= innerWidth)")
    tab.set_viewport_size(size)

    tab.wait_for_timeout(PAUSE)  # scrubbing can be refused in less than that
    row_of(tab, "321").locator("button", has_text="Undo").click()
    assert row_of(tab, "321").locator("input").count() == 0
    tab.wait_for_timeout(PAUSE)
    row_of(tab, "321").locator("button", has_text="Approve").click()
    assert row_of(tab, "321").locator("input").input_value() == "ACCT1"
    row_of(tab, "321").locator("input").fill("SMITH-1")
    again.click()
    said = tab.locator("#confirmed")
    said.locator("p").first.wait_for(timeout=60_000)
    assert "*****321 is SMITH-1" in said.inner_text() and "is LEE-1" in said.inner_text()
    assert dict(read_dictionary(corpus.root / "accounts.xlsx")[len(before):]) == {
        "87654321": "SMITH-1", "345678901": "LEE-1"}
    copy = (corpus.out / "listed.csv").read_text()
    assert "Account SMITH-1\n" in copy and "\nLEE-1\n" in copy
    assert [p for p in tab.problems
            if not p.endswith("/favicon.ico") and "/api/confirm" not in p] == []


# Scenario: a number that looks like an SSN is really an account: click Change
# to account, then scrub again.
# Protects: the button says what will happen, the number goes into the
# dictionary with its own ID, and the copy holds that ID, not the SSN text.
# A failure means an account that looks like an SSN can't be added on the
# page, or is hidden as an SSN instead.
def test_change_to_account(corpus, server, tab):
    show_list(corpus, tab)
    before = read_dictionary(corpus.root / "accounts.xlsx")
    row_of(tab, "901").locator("button", has_text="Change to account").click()
    assert "Will be added as an account" in row_of(tab, "901").inner_text()
    again = tab.locator(".suspects button.primary")
    assert again.inner_text() == "Scrub again: add 1 account"
    again.click()
    said = tab.locator("#confirmed")
    said.locator("p").first.wait_for(timeout=60_000)
    [(number, new_id)] = read_dictionary(corpus.root / "accounts.xlsx")[len(before):]
    assert number == "345678901" and f"*****901 is {new_id}." in said.inner_text()
    assert "SSN" not in said.inner_text()
    assert (corpus.out / "listed.csv").read_text() == LISTED.replace("345678901", new_id)


# Scenario: look at a row's buttons in light and in dark mode.
# Protects: Approve is green, Deny is red, the others keep the plain colour,
# and the words on both are easy to read (contrast 4.5 or more).
# A failure means the colours are gone or swapped, or a button can't be read.
@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_approve_is_green_and_deny_is_red(corpus, server, tab, scheme):
    tab.emulate_media(color_scheme=scheme)
    show_list(corpus, tab)

    def colours(name):
        """The button's background and text colour, each as (red, green, blue)."""
        found = row_of(tab, "890").locator("button", has_text=name).evaluate(
            "b => [getComputedStyle(b).backgroundColor, getComputedStyle(b).color]")
        return [tuple(int(n) for n in re.findall(r"\d+", value)[:3]) for value in found]

    def light(colour):
        """How bright a colour is, from 0 to 1 (the WCAG formula)."""
        parts = [c / 255 / 12.92 if c <= 10 else ((c / 255 + 0.055) / 1.055) ** 2.4 for c in colour]
        return 0.2126 * parts[0] + 0.7152 * parts[1] + 0.0722 * parts[2]

    (approve, approve_text), (deny, deny_text) = colours("Approve"), colours("Deny")
    assert approve[1] == max(approve) and approve[1] > approve[0] + 40
    assert deny[0] == max(deny) and deny[0] > deny[1] + 40
    for back, words in ((approve, approve_text), (deny, deny_text)):
        dark, bright = sorted((light(back), light(words)))
        assert (bright + 0.05) / (dark + 0.05) >= 4.5
    assert colours("Change to SSN")[0] not in (approve, deny)


# Scenario: one number stands in 30 rows of a CSV; open its row in the list.
# Protects: every place is there, none is summed up as "more places".
# A failure means the person can't see everywhere a number is.
def test_every_place_is_listed(corpus, server, tab):
    show_list(corpus, tab, "Note\n" + "Account 87654321\n" * 30)
    row = row_of(tab, "321")
    assert row.locator("summary").inner_text() == "row 2, column A (Note) (+29)"
    row.locator("summary").click()
    row.locator("details p", has_text="row 31,").wait_for()
    assert row.locator("details p").all_inner_texts() == [
        "Why: after an account word.", *(f"row {n}, column A (Note)" for n in range(3, 32))]


# Scenario: a long number without a label is listed as Unsure: click Approve,
# then scrub again.
# Protects: it is added as an account and replaced by its own ID, and the
# numbers nobody decided about stay as they were.
# A failure means a number the scrubber was unsure of can't be approved, or
# stays readable after it was.
def test_approve_an_unsure_number(corpus, server, tab):
    show_list(corpus, tab)
    before = read_dictionary(corpus.root / "accounts.xlsx")
    assert tab.locator("h4", has_text="Unsure (1)").is_visible()
    assert names_in(row_of(tab, "766")) == ["Approve", "Change to SSN", "Deny"]
    assert row_of(tab, "766").locator("td").nth(1).inner_text() == "account"
    row_of(tab, "766").locator("button", has_text="Approve").click()
    assert "Will be added as an account" in row_of(tab, "766").inner_text()
    again = tab.locator(".suspects button.primary")
    assert again.inner_text() == "Scrub again: add 1 account"
    again.click()
    said = tab.locator("#confirmed")
    said.locator("p").first.wait_for(timeout=60_000)
    [(number, new_id)] = read_dictionary(corpus.root / "accounts.xlsx")[len(before):]
    assert number == "99887766" and f"*****766 is {new_id}." in said.inner_text()
    assert (corpus.out / "listed.csv").read_text() == LISTED.replace("99887766", new_id)
    assert tab.locator("h4", has_text="Unsure").is_hidden()


# Scenario: an 8-digit account is really an SSN that lost its leading zero:
# click Change to SSN, take it back, click it again, then scrub again.
# Protects: the type column follows the click; the number is replaced as an
# SSN and isn't added to the dictionary; the others stay.
# A failure means a number's type can't be changed on the page, or an SSN is
# saved in the dictionary.
def test_change_a_short_account_to_ssn(corpus, server, tab):
    show_list(corpus, tab)
    before = (corpus.root / "accounts.xlsx").read_bytes()
    row = row_of(tab, "321")
    kind = row.locator("td").nth(1)
    assert kind.inner_text() == "account"
    for name, shown in (("Change to SSN", "SSN"), ("Undo", "account"), ("Change to SSN", "SSN")):
        row.locator("button", has_text=name).click()
        assert kind.inner_text() == shown
        tab.wait_for_timeout(PAUSE)
    again = tab.locator(".suspects button.primary")
    assert again.inner_text() == "Scrub again: hide 1 SSN"
    again.click()
    tab.locator("#confirmed p", has_text="1 SSN replaced").wait_for(timeout=60_000)
    assert (corpus.out / "listed.csv").read_text() == LISTED.replace("87654321", "XXX-XX-XXXX")
    assert (corpus.root / "accounts.xlsx").read_bytes() == before


def make_listed(path):
    """Write the lines of LISTED as this type of file: cells, paragraphs or a page.

    The bare number comes first: right after a labelled account, a PDF's
    number counts as the next one in a list of accounts, not as an SSN.
    """
    lines = LISTED.splitlines()
    lines.insert(0, lines.pop(lines.index("345678901")))
    if path.suffix == ".xlsx":
        workbook = openpyxl.Workbook()
        for line in lines:  # the bare number as Excel keeps it, not as text
            workbook.active.append([int(line) if line.isdigit() else line])
        workbook.save(path)
    elif path.suffix == ".docx":
        document = docx.Document()
        for line in lines:
            document.add_paragraph(line)
        document.save(str(path))
    else:
        pdf = pymupdf.open()
        sheet = pdf.new_page()
        for n, line in enumerate(lines):
            sheet.insert_text((60, 80 + 40 * n), line)
        pdf.save(path)
        pdf.close()


# Scenario: an Excel, a Word and a PDF file, each with a new account, a number
# that looks like an SSN and two others. Click Approve on the first two and
# Deny on the others, scrub again and download the copy.
# Protects: the buttons work for every type of file: the account becomes its
# new ID, the SSN is replaced and not saved, the denied numbers stay, and the
# original file is unchanged.
# A failure means an approved number is still in the Excel, Word or PDF file
# the person downloads.
@pytest.mark.parametrize("kind", ["xlsx", "docx", "pdf"])
def test_approve_in_every_type_of_file(corpus, server, tab, kind):
    source = corpus.root / f"listed.{kind}"
    make_listed(source)
    original = source.read_bytes()
    before = read_dictionary(corpus.root / "accounts.xlsx")
    tab.set_input_files("#picker", source)
    tab.click("#scrub")
    tab.locator(".suspects").wait_for(timeout=60_000)
    first = everything_in(corpus.out / source.name)
    assert "87654321" in first and "345678901" in first  # readable until approved

    for number, name in (("87654321", "Approve"), ("345678901", "Approve"),
                         ("234567890", "Deny"), ("99887766", "Deny")):
        row_of(tab, number).locator("button", has_text=name).click()
        tab.wait_for_timeout(PAUSE)
    assert "Will be hidden as an SSN" in row_of(tab, "345678901").inner_text()
    again = tab.locator(".suspects button.primary")
    assert again.inner_text() == "Scrub again: add 1 account, hide 1 SSN"
    again.click()
    said = tab.locator("#confirmed")
    said.locator("p", has_text="1 SSN replaced").wait_for(timeout=60_000)
    [(number, new_id)] = read_dictionary(corpus.root / "accounts.xlsx")[len(before):]
    assert number == "87654321" and f"87654321 is {new_id}." in said.inner_text()

    with tab.expect_download() as waiting:
        tab.locator("#results a").click()
    copy = corpus.root / f"downloaded.{kind}"
    waiting.value.save_as(copy)
    text = everything_in(copy)
    assert leaks(text, ["87654321", "345-67-8901"]) == []
    for expected in (new_id, "XXX-XX-XXXX", "234567890", "99887766"):
        assert expected in text, expected
    assert source.read_bytes() == original
    assert [p for p in tab.problems if not p.endswith("/favicon.ico")] == []


# Scenario: double-click Approve, then double-click Deny on the first of two
# numbers in one group.
# Protects: the second click doesn't press the Undo that takes the button's place,
# and the row below is left alone.
# A failure means a double click undoes itself or decides another number.
def test_double_click_decides_one_row(corpus, server, tab):
    show_list(corpus, tab)
    row_of(tab, "321").locator("button", has_text="Approve").dblclick()
    assert names_in(row_of(tab, "321")) == ["Undo"]
    tab.wait_for_timeout(PAUSE)
    row_of(tab, "321").locator("button", has_text="Undo").click()
    tab.wait_for_timeout(PAUSE)
    row_of(tab, "321").locator("button", has_text="Deny").dblclick()
    assert names_in(row_of(tab, "321")) == ["Undo"]
    assert names_in(row_of(tab, "890")) == ["Approve", "Change to SSN", "Deny"]


# Scenario: the page has only just opened when the first button is clicked.
# Protects: that click counts.
# A failure means the first decision is silently lost.
def test_first_click_counts(corpus, server, tab):
    tab.add_init_script("performance.now = () => 50;")  # as right after opening
    tab.reload()
    show_list(corpus, tab)
    row_of(tab, "321").locator("button", has_text="Approve").click()
    assert names_in(row_of(tab, "321")) == ["Undo"]


# Scenario: double-click Scrub again.
# Protects: it is sent once: one row in the dictionary, no error.
# A failure means the second click adds the account again or shows an error
# in place of the results.
def test_double_click_scrubs_once(corpus, server, tab):
    show_list(corpus, tab)
    before = read_dictionary(corpus.root / "accounts.xlsx")
    row_of(tab, "321").locator("button", has_text="Approve").click()
    tab.locator(".suspects button.primary").dblclick()
    tab.locator("#confirmed p").first.wait_for(timeout=60_000)
    assert len(read_dictionary(corpus.root / "accounts.xlsx")) == len(before) + 1
    assert sum(a.split("?")[0].endswith("/api/confirm") for a in tab.addresses) == 1


# Scenario: Scrub again takes a while, and then fails.
# Protects: the button itself says that it is working, and afterwards offers
# the same decisions again.
# A failure means a slow scrub looks as if the click did nothing, or the
# button keeps saying "Scrubbing" although nothing is running.
def test_the_button_shows_the_progress(corpus, server, tab):
    show_list(corpus, tab)
    row_of(tab, "321").locator("button", has_text="Approve").click()
    held = []
    tab.route("**/api/confirm*", lambda route: held.append(route))
    again = tab.locator(".suspects button.primary")
    again.click()
    while not held:
        tab.wait_for_timeout(20)
    assert again.inner_text() == "Scrubbing…" and again.is_disabled()
    held.pop().fulfill(status=500, json={"error": "made-up problem"})
    tab.locator(".suspects p.error", has_text="made-up problem").wait_for()
    assert again.inner_text() == "Scrub again: add 1 account" and again.is_enabled()


# Scenario: the dictionary is open in Excel when Scrub again is clicked; it
# is closed and the button is clicked again.
# Protects: the reason stands beside the button, the decisions stay, and the
# second click works.
# A failure means everything has to be decided again.
def test_refused_click_keeps_the_decisions(corpus, server, tab):
    show_list(corpus, tab)
    lock = corpus.root / "~$accounts.xlsx"
    lock.write_text("x")
    row_of(tab, "321").locator("button", has_text="Approve").click()
    again = tab.locator(".suspects button.primary")
    again.click()
    tab.locator(".suspects p.error", has_text="open in Excel").wait_for()
    assert names_in(row_of(tab, "321")) == ["Undo"]
    assert again.inner_text() == "Scrub again: add 1 account" and again.is_enabled()
    lock.unlink()
    again.click()
    tab.locator("#confirmed p").first.wait_for(timeout=60_000)


# Scenario: the file is changed on disk between the scrub and Scrub again.
# Protects: browsers that refuse to send it say so and nothing is added;
# others send the new content, which is then scrubbed as a whole.
# A failure means the dictionary changes although the copy wasn't made again.
def test_changed_file_adds_nothing_or_all(corpus, server, tab):
    source = show_list(corpus, tab)
    before = read_dictionary(corpus.root / "accounts.xlsx")
    row_of(tab, "321").locator("button", has_text="Approve").click()
    source.write_text(LISTED + "more 87654321\n")
    tab.locator(".suspects button.primary").click()
    failed = tab.locator(".suspects p.error", has_text="Couldn't send listed.csv")
    failed.or_(tab.locator("#confirmed p").first).first.wait_for(timeout=60_000)
    if failed.count():
        assert read_dictionary(corpus.root / "accounts.xlsx") == before
        assert "87654321" in (corpus.out / "listed.csv").read_text()
    else:
        assert "87654321" not in (corpus.out / "listed.csv").read_text()


# Scenario: as the page opens, scrub two files with the same new account and
# approve it on the Overview while another tab was open before.
# Protects: the list is on the Overview with full numbers; Scrub again draws
# the tabs afresh, for both files; what was done shows on every tab; the
# files' notes no longer say "still readable".
# A failure means numbers can't be approved in a run of several files, or a
# file's tab still shows the earlier results.
def test_approve_in_a_run_of_several_files(corpus, server, tab):
    sources = [corpus.root / "one.csv", corpus.root / "two.csv"]
    for source in sources:
        source.write_text("Note\nAccount 87654321\n")
    tab.set_input_files("#picker", sources)
    tab.click("#scrub")
    tab.locator("#progress", has_text="Done.").wait_for(timeout=60_000)
    assert "1 still readable" in tab.locator("#result-tab-2").inner_text()
    tab.click("#result-tab-1")
    assert tab.locator(".suspects").is_hidden()
    tab.click("#result-tab-0")
    assert "one.csv" in row_of(tab, "87654321").inner_text()
    row_of(tab, "87654321").locator("button", has_text="Approve").click()
    tab.locator(".suspects button.primary").click()
    tab.locator("#confirmed p", has_text="87654321 is").wait_for(timeout=60_000)
    assert tab.locator("#result-tabs button").count() == 3
    for number, source in enumerate(sources, 1):
        tab.click(f"#result-tab-{number}")
        assert tab.locator(f"#result-tab-{number} .tab-note").inner_text() == "1 replaced"
        assert tab.locator("#confirmed").is_visible()
        assert "87654321" not in (corpus.out / source.name).read_text()
    assert tab.locator("#readable").is_hidden()


# Scenario: the settings are still being saved when Scrub again is clicked.
# Protects: nothing is sent yet, the page says why, the decision stays, and
# the click works once the settings are saved.
# A failure means the files are scrubbed again with the old settings.
def test_scrub_again_waits_for_the_settings(corpus, server, tab):
    show_list(corpus, tab)
    row_of(tab, "321").locator("button", has_text="Approve").click()
    held = []
    tab.route("**/api/settings/save*", lambda route: held.append(route))
    tab.click("#tab-settings")
    tab.select_option("#set-accounts-mode", "last3")
    tab.click("#edit-save")
    while not held:
        tab.wait_for_timeout(20)
    tab.click("#tab-scrub")
    tab.locator(".suspects button.primary").click()
    tab.locator(".suspects p.error", has_text="settings are still being saved").wait_for()
    assert not [a for a in tab.addresses if "/api/confirm" in a]
    held.pop().continue_()
    tab.locator("#edit-status", has_text="Saved 1 change.").wait_for(state="attached")
    # The page reads the settings again after saving; until then it may refuse.
    done = tab.locator("#confirmed p").first
    for _ in range(100):
        again = tab.locator(".suspects button.primary:enabled")
        if again.count() and not done.count():
            again.click()
        tab.wait_for_timeout(100)
        if done.count():
            break
    done.wait_for(timeout=60_000)


# Scenario: a CSV with an SSN, a text file, and a .docx that cannot be opened;
# one file has a suspected number left in its scrubbed copy.
# Protects: a tab per file appears; each tab's note says the right status;
# clicking a tab shows only that file's section; the warning stays visible on
# every tab; the arrow, Home and End keys move between tabs; the Settings tab
# leaves the chosen file alone; the Overview lists problem files first, with
# their messages, and opens and downloads files; a missing copy gives an error
# beside its link; a one-file run after this one has no tabs.
# A failure means a file's results can't be reached, or a tab hides the warning.
def test_results_by_file(corpus, server, tab):
    good_csv = corpus.root / "a.csv"
    good_csv.write_text("Note\nSSN 123-45-6789\nAccount 87654321\n")
    bad_docx = corpus.root / "bad.docx"
    bad_docx.write_bytes(b"not a docx")
    notes_txt = corpus.root / "notes.txt"
    notes_txt.write_text("hello world\n")
    tab.set_input_files("#picker", [good_csv, bad_docx, notes_txt])
    tab.click("#scrub")
    tab.locator("#progress", has_text="Done.").wait_for(timeout=60_000)

    # Tab strip: Overview (tab-0), a.csv (tab-1), bad.docx (tab-2), notes.txt (tab-3).
    assert tab.locator("#result-tabs").is_visible()
    assert tab.locator("#result-tabs button").count() == 4
    assert tab.locator("#result-tab-0").get_attribute("aria-selected") == "true"
    assert "failed" in tab.locator("#result-tab-2").inner_text()
    assert "skipped" in tab.locator("#result-tab-3").inner_text()

    # a.csv's tab and its own page say that a number is still readable there.
    assert tab.locator("#result-tab-1 .tab-note").inner_text() == "1 replaced \u00b7 1 still readable"
    hint = tab.locator("#result-panel-1 > .hint").text_content()
    assert hint == "1 suspected number still readable in this copy or its name; see the list on the Overview tab."

    # The warning is visible from the start (a.csv has a readable number).
    assert "STILL READABLE" in tab.locator("#readable").inner_text()

    # The Overview's table: failed, then skipped, then the rest, though a.csv
    # was added first. A file without a copy has no counts and no link.
    rows = tab.locator("#files-overview tr")
    cells = [rows.nth(n).locator("td").all_inner_texts() for n in range(1, rows.count())]
    assert [row[0].split("\n")[0] for row in cells] == ["bad.docx", "notes.txt", "a.csv"]
    assert [row[1].lower() for row in cells] == ["failed", "skipped", "ok"]
    assert len(cells[0][0].split("\n")) > 1 and len(cells[1][0].split("\n")) > 1  # their messages
    assert cells[0][2:] == cells[1][2:] == ["", "", "", "", ""]
    assert cells[2][2:] == ["1", "0", "1", "0", "Download"]
    # The columns count in two ways, and the page says so.
    assert "Still readable counts each number once" in tab.locator("#files-overview .hint").first.inner_text()
    assert "1 skipped" in tab.locator("#summary").inner_text()
    assert "1 failed" in tab.locator("#summary").inner_text()
    # A name opens that file's tab, not the tab at the row's place.
    tab.locator("#files-overview button", has_text="a.csv").click()
    assert tab.evaluate("document.activeElement.id") == "result-tab-1"
    assert tab.locator("#result-panel-1").is_visible()
    # Its download link works; with the copy gone, the error shows beside it.
    tab.click("#result-tab-0")
    link = tab.locator("#files-overview a")
    with tab.expect_download() as waiting:
        link.click()
    waiting.value.save_as(corpus.root / "from-overview.csv")
    assert (corpus.root / "from-overview.csv").read_bytes() == (corpus.out / "a.csv").read_bytes()
    (corpus.out / "a.csv").unlink()
    link.click()
    tab.locator("#files-overview .error", has_text="Can't download this file").wait_for()
    assert tab.url == server.url

    all_panels = tab.locator("#overview, #results > section")
    for tab_index in range(4):
        tab.click(f"#result-tab-{tab_index}")
        visible = sum(1 for i in range(all_panels.count())
                      if all_panels.nth(i).is_visible())
        assert visible == 1, f"tab {tab_index}: expected 1 visible panel, got {visible}"
        assert tab.locator("#readable").is_visible()
        assert "STILL READABLE" in tab.locator("#readable").inner_text()

    # Keyboard: each key moves both the selection and the focus, and wraps.
    tab.click("#result-tab-0")
    for key, expected in (("ArrowDown", 1), ("End", 3), ("ArrowDown", 0), ("ArrowUp", 3), ("Home", 0)):
        tab.keyboard.press(key)
        assert tab.evaluate("document.activeElement.id") == f"result-tab-{expected}", key
        assert tab.locator("#result-tabs [aria-selected=true]").get_attribute("id") == f"result-tab-{expected}", key

    # A trip to Settings and back leaves the same file selected.
    tab.click("#result-tab-2")
    tab.click("#tab-settings")
    assert tab.locator("#panel-scrub").is_hidden()
    tab.click("#tab-scrub")
    assert tab.locator("#result-tab-2").get_attribute("aria-selected") == "true"
    assert tab.locator("#result-panel-2").is_visible() and tab.locator("#overview").is_hidden()

    # A one-file run afterwards must not show tabs.
    # After a successful run chosen is already cleared by the page.
    single = corpus.root / "solo.csv"
    single.write_text("Note\nhello\n")
    tab.set_input_files("#picker", single)
    tab.click("#scrub")
    tab.locator("#progress", has_text="Done.").wait_for(timeout=60_000)
    assert tab.locator("#result-tabs").is_hidden()


# Scenario: 500 files are returned from the server; one file name is an XSS
# payload, two files have equal masked names, one has a very long name, and
# the last failed.
# Protects: 500 tabs appear without breaking layout; XSS names are shown as
# text, not HTML; equal names get a "(file N)" suffix; the tab list is
# scrollable within the viewport; the End key reaches the last tab, with the
# warning still in view.
# A failure means a large run can't be read, or a file name can run code.
def test_many_files_stay_usable(corpus, server, tab):
    tab.set_viewport_size({"width": 1200, "height": 800})
    # Build a fake 500-file result without uploading real files.
    names = ["<img src=x onerror=alert(1)>.csv",
             "Stmt *****321.csv", "Stmt *****321.csv"] + \
            ["n" * 196 + ".csv"] + [f"file{i}.csv" for i in range(4, 499)] + \
            ["failed_file.csv"]
    statuses = ["ok"] * 499 + ["failed"]
    files = [{"name": n, "status": s, "message": "read error" if s == "failed" else "",
              "replacements": [], "warnings": [], "download": None, "readable": 0}
             for n, s in zip(names, statuses)]
    files[250]["warnings"] = ["check this one"]
    result = {
        "exit_code": 0, "error": None, "files": files,
        "readable_note": "WARNING: test", "suspects": {"likely": {"total": 0, "items": []},
                                          "possible_ssn": {"total": 0, "items": []},
                                          "unsure": {"total": 0, "items": []}},
        "denied": [], "confirmed": None,
        "output_folder": "/tmp/out", "show_originals": False, "run": "fake-run",
    }
    tab.route("**/api/run*", lambda route: route.fulfill(json=result))
    # Upload a single real file to satisfy the upload step.
    single = corpus.root / "tiny.txt"
    single.write_text("hello\n")
    tab.set_input_files("#picker", single)
    tab.click("#scrub")
    tab.locator("#progress", has_text="Done.").wait_for(timeout=60_000)

    # 500 files → 501 tabs (Overview + 500 files).
    assert tab.locator("#result-tabs button").count() == 501
    # The Overview lists them all: the failed file, the one with a warning, the
    # rest in the run's order.
    listed = tab.locator("#files-overview button").all_inner_texts()
    assert len(listed) == 500
    assert listed[:3] == ["failed_file.csv", "file250.csv", names[0]]
    assert "1 file with warnings" in tab.locator("#summary").inner_text()
    # XSS name shown as text: no img element injected; the payload appears as
    # literal characters in the tab text (angle brackets visible, not parsed).
    assert tab.locator("#result-view img").count() == 0
    assert "onerror" in tab.locator("#result-tab-1").inner_text()
    # Equal masked names get a disambiguation suffix.
    assert "(file 2)" in tab.locator("#result-tab-2").inner_text()
    assert "(file 3)" in tab.locator("#result-tab-3").inner_text()
    # Last file's tab says "failed".
    assert "failed" in tab.locator("#result-tab-500").inner_text()

    # The tab list fits within the viewport height.
    list_box = tab.locator("#result-tabs").bounding_box()
    assert list_box["height"] <= tab.viewport_size["height"]

    # End key from the first tab moves focus to the last tab.
    tab.click("#result-tab-0")
    tab.locator("#result-tab-0").press("End")
    assert tab.locator("#result-tab-500").get_attribute("aria-selected") == "true"
    # The whole last tab is in view, and so is the warning above the list.
    vp = tab.viewport_size
    for name in ("#result-tab-500", "#readable"):
        box = tab.locator(name).bounding_box()
        assert box["y"] >= 0 and box["y"] + box["height"] <= vp["height"], name

    # No horizontal scroll at 1200px.
    assert tab.evaluate(
        "document.documentElement.scrollWidth <= document.documentElement.clientWidth"
    )
    tab.unroute("**/api/run*")


# Scenario: a run's results in a phone-wide window, with an output folder whose
# long path has no space or dash to break at.
# Protects: the path wraps, so the page doesn't scroll sideways.
# A failure means part of the results is out of view in a narrow window.
def test_long_output_folder_wraps(corpus, server, tab):
    tab.set_viewport_size({"width": 375, "height": 800})
    groups = ("likely", "possible_ssn", "unsure")
    result = {"exit_code": 0, "error": None, "readable_note": "", "denied": [], "confirmed": None,
              "files": [{"name": "a.csv", "status": "ok", "message": "", "replacements": [],
                         "warnings": [], "download": None, "readable": 0}],
              "suspects": {group: {"total": 0, "items": []} for group in groups},
              "output_folder": "/" + "folder" * 20, "show_originals": False, "run": "fake-run"}
    tab.route("**/api/run*", lambda route: route.fulfill(json=result))
    single = corpus.root / "narrow.txt"
    single.write_text("hello\n")
    tab.set_input_files("#picker", single)
    tab.click("#scrub")
    tab.locator("#progress", has_text="Done.").wait_for(timeout=60_000)
    assert "folderfolder" in tab.locator("#summary").inner_text()
    assert tab.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
