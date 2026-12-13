"""
File handlers: one module per file type.

WHERE IT SITS
    cli.py picks a handler by file extension with handler_for() and calls it
    with (source, target, scrubber). The handler reads the source, sends each
    piece of text through TextScrubber.scrub(), and writes the scrubbed copy
    to target.

KEY RULES (every handler follows them)
    * Never write to the source file; only to target.
    * Always write target, even when nothing changed, so the output folder
      holds a complete scrubbed set.
    * Return a FileResult with every Replacement made and any warnings
      (things the user should check by hand). Warnings never contain an
      original sensitive number.
    * Raise an exception if the file can't be processed; cli.py reports it
      and moves on to the next file.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional

from scrubber.scrub import Replacement


@dataclass
class FileResult:
    """What a handler did to one file."""

    replacements: List[Replacement] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    skipped: Optional[str] = None  # reason the file was not scrubbed at all


# The signature every handler function has.
Handler = Callable[[Path, Path, "TextScrubber"], FileResult]  # noqa: F821


def _registry() -> Dict[str, Handler]:
    """Map lower-case extension -> handler function.

    Imported lazily so loading one handler's library (PyMuPDF is large)
    isn't needed just to list supported types.
    """
    from scrubber.handlers.csv_handler import scrub_csv
    from scrubber.handlers.excel_handler import scrub_xlsx

    registry: Dict[str, Handler] = {".csv": scrub_csv, ".xlsx": scrub_xlsx}
    try:
        from scrubber.handlers.word_handler import scrub_docx
        registry[".docx"] = scrub_docx
    except ImportError:  # pragma: no cover - added in a later unit
        pass
    try:
        from scrubber.handlers.pdf_handler import scrub_pdf
        registry[".pdf"] = scrub_pdf
    except ImportError:  # pragma: no cover - added in a later unit
        pass
    return registry


def handler_for(path: Path) -> Optional[Handler]:
    """Return the handler for path's extension, or None if unsupported."""
    return _registry().get(Path(path).suffix.lower())


def supported_extensions() -> List[str]:
    """Sorted list of supported extensions, for messages."""
    return sorted(_registry())
