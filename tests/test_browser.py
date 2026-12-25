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

import pytest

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


# Scenario: add one file of each type, remove one and add it back, scrub,
# download every result, then press Ctrl+C in the page's terminal with the
# browser still open.
# Protects: the whole job works in this browser; downloads are the saved
# files and hold no planted number; the page says what is still readable,
# shows masked numbers only, asks nothing of any other address and has no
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
    for _ in range(2):
        tab.set_input_files("#picker", source)
        tab.click("#scrub")
        tab.locator("#suspects td.num").first.wait_for(timeout=60_000)
        assert "likely account number" in tab.locator("#readable").inner_text()
        tab.route("**/api/clear*", lambda route: route.abort())
        tab.set_input_files("#picker", source)
        tab.click("#scrub")
        tab.locator("#run-error").wait_for()
        assert tab.locator("#readable").is_hidden() and tab.locator("#suspects td").count() == 0
        assert tab.locator("#results *").count() == 0 and tab.locator("#summary").inner_text() == ""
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
    tab.set_input_files("#picker", corpus.inputs / "clients.csv")
    tab.click("#scrub")
    tab.locator("#progress", has_text="Done.").wait_for(timeout=60_000)
    assert re.search(r"\*{3,}\d{3}", (corpus.out / "clients.csv").read_text(encoding="utf-8"))


# Scenario: a CSV with one SSN repeated seven times then another SSN once;
# both share their last four digits when masked, so they are look-alikes.
# Protects: the results table has one row per distinct number (not one per
# occurrence), the Times cell counts how often each was replaced, look-alike
# labels appear on both rows, and the "more places" detail expands correctly.
# A failure means repeated replacements appear as separate rows, two
# different numbers are merged into one row, or the detail expansion fails.
def test_repeats_become_one_row(corpus, server, tab):
    source = corpus.root / "repeats.csv"
    rows = "\n".join(f"row{n},123-45-6789" for n in range(1, 8))
    source.write_text(f"Name,SSN\n{rows}\nrow8,234-56-6789\n")
    tab.set_input_files("#picker", source)
    tab.click("#scrub")
    tab.locator("#progress", has_text="Done.").wait_for(timeout=60_000)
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
    # 7 occurrences, PLACES_SHOWN=5 shown directly, 2 in the detail.
    summary = tab.locator("#results details summary")
    assert summary.inner_text() == "2 more places"
    summary.click()
    # After expanding, the last of the seven rows (row 8 of the CSV) is visible.
    assert "row 8, column B (SSN)" in table_rows.nth(1).inner_text()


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
