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
      attribute, every text node and tail, and joined paragraph text.
    * The post-save check re-reads EVERY XML part of the saved file. If any
      replaced value (long enough to be unambiguous) or any SSN-shaped number
      can still be found, the output is deleted and an error is raised: an
      unsafe file never reaches the output folder.
"""

from __future__ import annotations

import zipfile
from pathlib import Path
from typing import Iterable, List

from lxml import etree

from scrubber.safety import leftover_reason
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


def xml_strings(data: bytes) -> List[str]:
    """Every piece of text in one XML part, for the post-save check.

    Wider than what scrub_xml_part() edits, because reading can't break
    anything: every text node, every tail, EVERY attribute value, and the
    joined text of each paragraph ("p" element) and of the whole part
    so a value split across several nodes is still seen.
    """
    root = etree.fromstring(data, safe_parser())
    strings = ["".join(root.itertext())]
    for element in root.iter():
        if not isinstance(element.tag, str):
            continue
        strings += [element.text or "", element.tail or ""]
        strings.extend(element.attrib.values())
        if etree.QName(element).localname == "p":
            strings.append("".join(element.itertext()))
    return strings


def verify_output(target: Path, replacements: List[Replacement], scrubber: TextScrubber) -> None:
    """Re-read every XML part of a saved Office file; fail if anything is left.

    On failure the output is deleted and ValueError names the part (never
    the value). The archive is closed BEFORE deleting: Windows refuses to
    delete a file that is still open, which would leave the unsafe output.
    """
    failure = None
    with zipfile.ZipFile(target) as archive:
        for name in archive.namelist():
            if not is_xml_part(name):
                continue
            reason = leftover_reason(xml_strings(archive.read(name)), replacements,
                                     scrubber.settings.min_digits, scrubber.left_inside)
            if reason:
                failure = f"safety check failed: {reason} in {name}; output not written"
                break
    if failure:
        target.unlink()
        raise ValueError(failure)
