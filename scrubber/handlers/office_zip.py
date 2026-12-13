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
    * The post-save check re-reads EVERY XML part of the saved file. If any
      replaced value (long enough to be unambiguous) or any SSN-shaped number
      can still be found, the output is deleted and an error is raised: an
      unsafe file never reaches the output folder.
"""

from __future__ import annotations

import re
import zipfile
from pathlib import Path
from typing import Iterable, List, Optional

from lxml import etree

from scrubber.detectors import digits_only, find_formatted_ssns, normalize_separators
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
                    "value", "name", "display", "location"}
# "val" holds text only on these elements (form-field default, content-control
# title/tag, help text); elsewhere it is a colour, size or code.
_TEXT_VAL_ELEMENTS = {"default", "alias", "tag", "helpText", "statusText", "format"}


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
    """Every text node and text attribute of one XML part (for checking)."""
    root = etree.fromstring(data, safe_parser())
    strings = []
    for element in root.iter():
        if not isinstance(element.tag, str):
            continue
        if element.text:
            strings.append(element.text)
        strings.extend(element.get(name) for name in text_attributes(element))
    return strings


def leftover_reason(strings: Iterable[str], replacements: List[Replacement],
                    min_digits: int) -> Optional[str]:
    """Return why the strings are unsafe, or None if they are clean.

    Unsafe means one of:
      * a replaced value can still be found as a whole number. Only values
        with at least min_digits digits (and every SSN) are checked: a short
        known account number ("12345") is only replaced in account context,
        so the same digits may rightly remain elsewhere (a ZIP code);
      * an SSN-shaped number (123-45-6789) is still present.
    The reason never contains the value itself.
    """
    text = normalize_separators("\n".join(strings))
    for record in replacements:
        if record.kind != "ssn" and len(digits_only(record.original)) < min_digits:
            continue
        original = normalize_separators(record.original)
        if re.search(r"(?<!\d)" + re.escape(original) + r"(?!\d)", text):
            return f"a replaced {record.kind} value is still readable"
    if find_formatted_ssns(text):
        return "an SSN is still readable"
    return None


def verify_output(target: Path, replacements: List[Replacement], min_digits: int) -> None:
    """Re-read every XML part of a saved Office file; fail if anything is left.

    On failure the output is deleted and ValueError names the part (never
    the value).
    """
    with zipfile.ZipFile(target) as archive:
        for name in archive.namelist():
            if not is_xml_part(name):
                continue
            reason = leftover_reason(xml_strings(archive.read(name)), replacements, min_digits)
            if reason:
                target.unlink()
                raise ValueError(f"safety check failed: {reason} in {name}; output not written")
