"""
Document scrubber: removes SSNs and the account numbers you list from documents.

WHERE IT SITS
    This package is a command-line tool that runs entirely on your own
    computer. It never opens a network connection.

DATA FLOW
    cli.py           reads the command line and settings.ini (settings.py)
      -> handlers/   opens each file type (CSV, Excel, Word, PDF) and hands
                     every piece of text to the TextScrubber
      -> scrub.py    finds sensitive values (detectors.py) and picks their
                     replacements (dictionary.py for account IDs)
      -> report.py   prints every change that was made and the suspected account
                     numbers left readable (originals masked)

KEY RULES
    * Original files are never modified; scrubbed copies go to an output folder.
    * Full original numbers are never printed unless --show-originals is used.
      The Excel list of suspected accounts (cli.py) is the one file with them.
"""

__version__ = "1.0.0"
