# Rules for AI agents working in this repo

Short rules for any agent (planner, coder, tester, reviewer, or a direct
session) changing document_scrubber. They follow the same principles as
Journeyman-platform, adapted to a Python tool that scrubs SSNs and account
numbers from files on the user's own computer.

## Before you change anything
- Read [README.md](README.md), especially "How the code is organised", and
  the top-of-file comment of every module you'll touch. Something that looks
  odd may be deliberate: the KEY RULES in those comments say why.
- Features go through the `/feature` pipeline when it is installed: plan
  first, wait for the user's "yes", small commits, tests, review until there
  are no findings, then a PR into `dev`.

## Rules every change follows
1. **Real data never leaves the user's files.** Never put a real SSN or
   account number into code, tests, fixtures, logs, reports, error messages,
   commit messages or PR text. Tests build made-up numbers during the run;
   nothing real is committed. `settings.ini` and `data/` stay out of git.
   The command line's report shows the original numbers masked by default. The
   page (`scrubber/ui.py`) runs only on the user's own computer and shows them
   in full by default, with a checkbox to mask them.
2. **Offline only.** The scrubber never connects to the internet. The page
   (`scrubber/ui.py`) listens on 127.0.0.1 only and loads nothing from
   outside. Don't add a library, call or asset that reaches the network. The
   test suite blocks the network, so don't weaken that block
   (`tests/conftest.py`, `tests/offline_guard/`).
3. **Never miss, never damage.** A change must not let an SSN or account
   number through, and must not alter text that isn't one (phones, dates,
   amounts). Replacements never contain an original number, so scrubbing
   twice changes nothing. Original files are never changed. Every handler's
   output still passes `safety.py`.
4. **Heavy comments.** A block comment at the top of every file (WHERE IT
   SITS, DATA FLOW, KEY RULES), a docstring or comment above every class and
   function (public or not), inline comments on each meaningful step, and
   above every test:
   ```python
   # Scenario: <what the test sets up>.
   # Protects: <the behaviour it guarantees>.
   # A failure means <what broke for the user>.
   ```
   No stale comments: when the code changes, its comments change with it.
5. **Docs change with the code, in the same PR.** Update the README sections
   a change affects (usage, settings, "What gets scrubbed", "How the code is
   organised") and `settings.example.ini` for any new setting. A new module
   gets a line in "How the code is organised".
6. **Tests come with every change.** One test file per module, plus
   `tests/test_end_to_end.py` for whole-program behaviour. Line+branch
   coverage stays at or above 90% (`pytest.ini` enforces it).
7. **Config needs the user's approval.** Don't change `requirements.txt`,
   `requirements-dev.txt`, `pytest.ini`, `.github/workflows/`, `.gitignore`,
   `settings.example.ini` defaults or `.claude/` settings without explicit
   approval: show the diff and wait. Dependencies stay pinned to an exact
   version with `--hash=` checksums.
8. **Release checks.** Every feature PR adds
   `docs/release-checks/unreleased/<PR#>-<slug>.md`, in the same format as the
   files already there: front matter (pr, title, commits, areas, resolves),
   "Verified before merge to dev", and "Check before merge to main" items
   numbered `RC-<PR#>-NN` with What / How / Expected.
9. **Branches.** Feature branches are `platform/<slug>` and go into `dev`
   (stacked on an open PR when they depend on it); only `dev` merges into
   `main`. Never push to `main`. Commits use the
   `type(platform): summary` style (`feat`, `fix`, `perf`, `test`, `docs`).

## Checks before you say you're done
```bash
source .venv/bin/activate
```
```bash
python -m pytest
```
All tests pass and coverage is at least 90%. CI runs the same suite on
Windows and macOS with Python 3.12, the only supported version, so don't use
anything newer than Python 3.12 allows. Linux is tested only if you run it there.
