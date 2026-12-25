"""
Shared helpers for Office files (.docx, .xlsx), which are zip files of XML.

WHERE IT SITS
    Used by word_handler.py and excel_handler.py:
      * check_zip_limits()   before opening a file (zip-bomb protection)
      * safe_parser()        to parse any XML part safely
      * scrub_xml_part()     scrub every text node and text attribute of one part
      * verify_output()      after saving: prove nothing sensitive is left

KEY RULES
    * XML is parsed with entity expansion, DTD loading and network access
      turned off, so a malicious file can't expand into gigabytes or make the
      parser fetch anything.
    * Only attributes known to hold text are EDITED (text_attributes()), so
      codes like revision IDs are never changed. The check READS every
      attribute, every text node and tail, and the joined text of each
      paragraph, cell and part.
    * A longer number left on purpose although it holds a dictionary account is
      listed for the user, so the check leaves it out, but only where it stands
      whole. Everything around it is still checked.
    * The post-save check re-reads EVERY XML part of the saved file. If any
      replaced value (long enough to be unambiguous) or any SSN-shaped number
      can still be found, the output is deleted and an error is raised: an
      unsafe file never reaches the output folder.
"""

from __future__ import annotations

import re
import zipfile
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional, Tuple

from lxml import etree

from scrubber.safety import blanker, leftover_reason
from scrubber.scrub import Replacement, TextScrubber

# Limits on what we are willing to unpack (uncompressed sizes).
MAX_ENTRIES = 10_000
MAX_ENTRY_BYTES = 200 * 1024 * 1024
MAX_TOTAL_BYTES = 1024 * 1024 * 1024

# Parts that hold XML we can read and scrub.
_XML_SUFFIXES = (".xml", ".rels", ".vml")

# Attributes that hold human-readable text (by local name). Others hold
# codes, sizes, colours or revision IDs (w:rsidR="00123456") that must never
# be changed, or the file breaks.
_TEXT_ATTRIBUTES = {"instr", "descr", "title", "Target", "tooltip", "displayText",
                    "value", "name", "display", "location", "alt", "string", "anchor"}
# "val" holds text only on these elements (form-field default and drop-down
# entries, content-control title/tag, help text, document variables);
# elsewhere it is a colour, size or code.
_TEXT_VAL_ELEMENTS = {"default", "alias", "tag", "helpText", "statusText", "format",
                      "docVar", "listEntry"}


def text_attributes(element) -> List[str]:
    """Names of this element's attributes that hold human-readable text."""
    names = []
    for name in element.attrib:
        local = etree.QName(name).localname
        if local in _TEXT_ATTRIBUTES or (
                local == "val" and etree.QName(element).localname in _TEXT_VAL_ELEMENTS):
            names.append(name)
    return names


def check_zip_limits(path: Path) -> None:
    """Raise ValueError if the zip is too big to unpack safely (zip bomb)."""
    with zipfile.ZipFile(path) as archive:
        entries = archive.infolist()
    if len(entries) > MAX_ENTRIES:
        raise ValueError(f"file has too many parts ({len(entries)}) to process safely")
    for info in entries:
        if info.file_size > MAX_ENTRY_BYTES:
            raise ValueError(f"{info.filename} is too large to process safely")
    if sum(info.file_size for info in entries) > MAX_TOTAL_BYTES:
        raise ValueError("file is too large to process safely")


def is_xml_part(name: str) -> bool:
    """True for zip entries holding XML (by extension)."""
    return name.lower().endswith(_XML_SUFFIXES)


def safe_parser() -> etree.XMLParser:
    """An XML parser that never expands entities or fetches anything."""
    return etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=False,
                           load_dtd=False, dtd_validation=False)


def scrub_xml_part(data: bytes, label: str, scrubber: TextScrubber,
                   replacements: List[Replacement], skip_tags: Iterable[str] = ()) -> bytes:
    """Scrub every text node and text attribute in one XML part.

    label      shown as the location in the report ("docProps/app.xml")
    skip_tags  element tags whose own text is handled elsewhere (Word's
               paragraph text), so it isn't scrubbed twice
    Returns the new XML bytes, or the original bytes when nothing changed.
    """
    root = etree.fromstring(data, safe_parser())
    skip = set(skip_tags)
    changed = False
    for element in root.iter():
        if not isinstance(element.tag, str):
            continue  # comments and processing instructions
        if element.text and element.tag not in skip:
            new_text, records = scrubber.scrub(element.text, label)
            if records:
                element.text = new_text
                replacements.extend(records)
                changed = True
        # Text AFTER a child element ("SSN <b>x</b> 567-89-0123": the number
        # is the tail of <b>). It belongs to the parent, so scrub it too.
        if element.tail:
            new_tail, records = scrubber.scrub(element.tail, label)
            if records:
                element.tail = new_tail
                replacements.extend(records)
                changed = True
        for name in text_attributes(element):
            value = element.get(name)
            new_value, records = scrubber.scrub(value, f"{label} ({etree.QName(name).localname})")
            if records:
                element.set(name, new_value)
                replacements.extend(records)
                changed = True
    if not changed:
        return data
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)


# Elements whose text is one value or line of its own: a paragraph, a cell, a
# shared string or a comment in Excel, a formula, a stored value.
_BLOCKS = frozenset(("p", "c", "si", "is", "text", "f", "v"))
# Word elements that stand for a character.
MARKERS = {"tab": " ", "br": "\n", "cr": "\n", "noBreakHyphen": "-", "softHyphen": ""}
# The namespaces of Word and Excel text.
_WORD_XML = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_SHEET_XML = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
# Around text that only one reading of a tracked change has.
_DELETED = frozenset(("delText", "moveFrom"))
_INSERTED = frozenset(("ins", "moveTo"))
# Excel's page headers and footers hold "&L", "&C" and "&R" before each part.
_PAGE_TEXT = re.compile(r"(?:odd|even|first)(?:Header|Footer)")


def xml_strings(data: bytes, blank: Optional[Callable[[str], str]]
                ) -> Tuple[List[str], Optional[List[str]]]:
    """Every piece of text in one XML part, for the post-save check.

    blank  what safety.blanker() gave for the numbers left on purpose, or None
           if there are none
    Returns the texts, and the same texts with those numbers blanked out, or
    None if none of them is in this part.

    Wider than what scrub_xml_part() edits, because reading can't break
    anything: every text node, every tail, EVERY attribute value, and the
    joined text of each block (_BLOCKS) and of the whole part, so a value
    split across several nodes is still seen. In the whole part a line break
    follows each block, so two cells or paragraphs never read as one number.

    A number left on purpose is looked for the way the handlers read it: in
    a block's joined text, with tracked changes accepted, before them, and in
    field codes. Anything else inside a block (a picture's position, a formula)
    is read by itself. The number is then blanked in every node it runs through.
    """
    pieces: List[str] = []         # the part's text in order
    # "", "deleted", "inserted", "field" or "other" (read by itself), for each piece
    kinds: List[str] = []
    blocks: List[List[int]] = []   # the pieces of each block, or one outside any
    attributes: List[str] = []
    open_blocks: List[List[int]] = []
    open_tags: List[str] = []

    def add(text: str, kind: str = "") -> None:
        """Add one piece of text to the part and to the block it is in."""
        if text:
            (open_blocks[-1] if open_blocks else blocks).append(
                len(pieces) if open_blocks else [len(pieces)])
            pieces.append(text)
            kinds.append(kind)

    def kind_now(space: str) -> str:
        """The kind of text right inside the last opened element, of this namespace."""
        name = open_tags[-1]
        if space not in (_WORD_XML, _SHEET_XML) or name not in ("t", "delText", "instrText", *MARKERS):
            return "other"
        if name == "instrText":
            return "field"
        return ("deleted" if not _DELETED.isdisjoint(open_tags)
                else "inserted" if not _INSERTED.isdisjoint(open_tags) else "")

    root = etree.fromstring(data, safe_parser())
    for event, element in etree.iterwalk(root, events=("start", "end", "comment", "pi")):
        if not isinstance(element.tag, str):  # a comment or an unexpanded entity
            if event != "start":
                add(element.tail or "", "other")
            continue
        name, space = etree.QName(element).localname, etree.QName(element).namespace
        if event == "start":
            attributes.extend(element.attrib.values())
            open_tags.append(name)
            if name in _BLOCKS:
                open_blocks.append([])
            text = element.text or ""
            if _PAGE_TEXT.fullmatch(name):
                text = re.sub("&[LCR]", "\n\n", text)
            add((MARKERS.get(name, "") if space == _WORD_XML else "") + text, kind_now(space))
        else:
            open_tags.pop()
            if name in _BLOCKS:
                blocks.append(open_blocks.pop())
                pieces.append("\n")  # in no block
                kinds.append("")
            add(element.tail or "", "other")

    readings = []  # the pieces read together, each block in every way it can be read
    for block in blocks:
        readings.append(block)
        if any(kinds[i] for i in block):
            for read in (("", "inserted"), ("", "deleted"), ("field",)):
                readings.append([i for i in block if kinds[i] in read])
            readings.extend([i] for i in block if kinds[i] == "other")

    def strings(parts: List[str]) -> List[str]:
        """The whole part, each reading, and each piece by itself."""
        return ["".join(parts)] + ["".join(parts[i] for i in r) for r in readings if len(r) > 1] + parts

    texts = strings(pieces) + attributes
    if blank is None:
        return texts, None
    changed: Dict[int, List[str]] = {}  # the pieces a number was blanked in, as characters
    for reading in readings:
        text = "".join(pieces[i] for i in reading)
        blanked = blank(text)
        if blanked == text:
            continue
        at = 0
        for i in reading:
            for offset in range(len(pieces[i])):
                if blanked[at + offset] != text[at + offset]:
                    changed.setdefault(i, list(pieces[i]))[offset] = blanked[at + offset]
            at += len(pieces[i])

    clean_attributes = [blank(a) for a in attributes]
    if not changed and clean_attributes == attributes:
        return texts, None
    cleared = ["".join(changed.get(i, piece)) for i, piece in enumerate(pieces)]
    return texts, strings(cleared) + clean_attributes


def verify_output(target: Path, replacements: List[Replacement], scrubber: TextScrubber) -> None:
    """Re-read every XML part of a saved Office file; fail if anything is left.

    On failure the output is deleted and ValueError names the part (never
    the value). The archive is closed BEFORE deleting: Windows refuses to
    delete a file that is still open, which would leave the unsafe output.
    """
    failure = None
    left, left_ssns = scrubber.left_inside | scrubber.left_ssns, scrubber.left_ssns
    blank = blanker(left) if left else None
    blank_ssns = blanker(left_ssns) if left_ssns else None
    with zipfile.ZipFile(target) as archive:
        for name in archive.namelist():
            if not is_xml_part(name):
                continue
            data = archive.read(name)
            strings, without = xml_strings(data, blank)
            without_ssns = xml_strings(data, blank_ssns)[1] if left_ssns else None
            reason = leftover_reason(strings, replacements, scrubber.settings.min_digits,
                                     without, without_ssns,
                                     confirmed_ssns=scrubber.confirmed_ssns)
            if reason:
                failure = f"safety check failed: {reason} in {name}; output not written"
                break
    if failure:
        target.unlink()
        raise ValueError(failure)
