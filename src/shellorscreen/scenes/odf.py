"""Read what a saved ODF document says, from its content.xml, without LibreOffice.

The graders of the open-document tasks read the file the application saved for
the user. This module turns that file's XML into plain Python values:

    sheets(content)      a spreadsheet's sheets, each a {(row, column): Cell} of the
                         cells that hold something (rows and columns count from 1)
    blocks(content)      a text document's headings, paragraphs and list items in order, as Block
    links(content)       every hyperlink of a text document as (text shown, address), in order
    plain_text(content)  all the text of a text document, one paragraph per line (tables included)
    node_text(element)   the text of one ODF element (spaces, tabs, line breaks honoured)
    content_of(path)     the content.xml bytes of a local .ods/.odt

A cell "holds something" when it has text or a formula. A cell with only a
style is what LibreOffice leaves behind after a deleted entry; it is empty here.
Repeated rows and columns (`number-rows-repeated`, `number-columns-repeated`),
which LibreOffice writes for runs of identical cells, are expanded for cells
that hold something and skipped for empty ones.
"""
from __future__ import annotations

import zipfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

OFFICE_NS = "urn:oasis:names:tc:opendocument:xmlns:office:1.0"
TEXT_NS = "urn:oasis:names:tc:opendocument:xmlns:text:1.0"
TABLE_NS = "urn:oasis:names:tc:opendocument:xmlns:table:1.0"

TABLE = f"{{{TABLE_NS}}}table"
TABLE_ROW = f"{{{TABLE_NS}}}table-row"
TABLE_CELL = f"{{{TABLE_NS}}}table-cell"
TABLE_COVERED_CELL = f"{{{TABLE_NS}}}covered-table-cell"
ROW_CONTAINERS = (f"{{{TABLE_NS}}}table-header-rows", f"{{{TABLE_NS}}}table-rows",
                  f"{{{TABLE_NS}}}table-row-group")
XLINK_NS = "http://www.w3.org/1999/xlink"
TEXT_P = f"{{{TEXT_NS}}}p"
TEXT_H = f"{{{TEXT_NS}}}h"
TEXT_A = f"{{{TEXT_NS}}}a"
TEXT_LISTS = (f"{{{TEXT_NS}}}list", f"{{{TEXT_NS}}}list-item", f"{{{TEXT_NS}}}list-header")
TEXT_SECTIONS = (f"{{{TEXT_NS}}}section", f"{{{TEXT_NS}}}table-of-content", f"{{{TEXT_NS}}}index-body")
TEXT_S = f"{{{TEXT_NS}}}s"
TEXT_TAB = f"{{{TEXT_NS}}}tab"
TEXT_BREAK = f"{{{TEXT_NS}}}line-break"

# A run of identical rows that holds content is expanded; a count this large
# means the file is not a hand-sized sheet and the reader should say so.
MAX_EXPANDED_REPEAT = 10_000


@dataclass(frozen=True)
class Cell:
    """What a cell shows (`text`), its formula, and what it holds: `value_type` is office:value-type ("string",
    "float", "date", "percentage", "currency", "boolean") and `value` the office:date-value, else office:value, else
    office:string-value, as written (a date cell holds "2026-07-23" whatever format it is displayed in)."""
    text: str
    formula: str | None = None
    value_type: str | None = None
    value: str | None = None


@dataclass
class Sheet:
    name: str
    cells: dict[tuple[int, int], Cell] = field(default_factory=dict)

    def text(self, row: int, column: int) -> str:
        cell = self.cells.get((row, column))
        return cell.text if cell else ""

    @property
    def last_row(self) -> int:
        return max((r for r, _ in self.cells), default=0)


def normal_text(value: str) -> str:
    return value.replace("\u00a0", " ").strip()


def node_text(node: ET.Element) -> str:
    """The text of an ODF element, honouring text:s, text:tab and line breaks."""
    parts: list[str] = []
    if node.text:
        parts.append(node.text)
    for child in node:
        if child.tag == TEXT_S:
            try:
                parts.append(" " * int(child.attrib.get(f"{{{TEXT_NS}}}c", "1")))
            except ValueError:
                parts.append(" ")
        elif child.tag == TEXT_BREAK:
            parts.append("\n")
        elif child.tag == TEXT_TAB:
            parts.append("\t")
        else:
            parts.append(node_text(child))
        if child.tail:
            parts.append(child.tail)
    return "".join(parts)


def content_of(path: str | Path) -> bytes:
    with zipfile.ZipFile(path) as archive:
        return archive.read("content.xml")


def _root(content: bytes | str) -> ET.Element:
    return ET.fromstring(content.encode("utf-8") if isinstance(content, str) else content)


def _repeat(element: ET.Element, attribute: str) -> int:
    try:
        return max(1, int(element.attrib.get(f"{{{TABLE_NS}}}{attribute}", "1")))
    except ValueError:
        return 1


def _rows(container: ET.Element):
    """The table:table-row elements of a table, in order, through header/row groups."""
    for child in container:
        if child.tag == TABLE_ROW:
            yield child
        elif child.tag in ROW_CONTAINERS:
            yield from _rows(child)


def _cell(element: ET.Element) -> Cell | None:
    text = normal_text("\n".join(node_text(p) for p in element.findall(TEXT_P)))
    formula = element.attrib.get(f"{{{TABLE_NS}}}formula")
    value = next((element.attrib[f"{{{OFFICE_NS}}}{name}"] for name in ("date-value", "value", "string-value")
                  if f"{{{OFFICE_NS}}}{name}" in element.attrib), None)
    if not text and not formula and value is None:
        return None
    return Cell(text, formula, element.attrib.get(f"{{{OFFICE_NS}}}value-type"), value)


def sheets(content: bytes | str) -> list[Sheet]:
    """Every sheet of a spreadsheet's content.xml, with the cells that hold something."""
    body = _root(content).find(f".//{{{OFFICE_NS}}}body/{{{OFFICE_NS}}}spreadsheet")
    if body is None:
        return []
    out: list[Sheet] = []
    for table in body.iter(TABLE):
        sheet = Sheet(table.attrib.get(f"{{{TABLE_NS}}}name", ""))
        row_number = 1
        for row in _rows(table):
            row_repeat = _repeat(row, "number-rows-repeated")
            column = 1
            held: list[tuple[int, Cell]] = []
            for element in row:
                if element.tag not in (TABLE_CELL, TABLE_COVERED_CELL):
                    continue
                column_repeat = _repeat(element, "number-columns-repeated")
                cell = _cell(element)
                if cell is not None:
                    held.extend((column + k, cell) for k in range(column_repeat))
                column += column_repeat
            if held and row_repeat > MAX_EXPANDED_REPEAT:
                raise ValueError(f"row {row_number} holds content and repeats {row_repeat} times")
            if held:
                for k in range(row_repeat):
                    for col, cell in held:
                        sheet.cells[(row_number + k, col)] = cell
            row_number += row_repeat
        out.append(sheet)
    return out


@dataclass(frozen=True)
class Block:
    kind: str                 # "h" heading, "p" paragraph, "li" paragraph inside a list
    text: str
    level: int | None = None  # a heading's outline level


def _walk_blocks(element: ET.Element, in_list: bool):
    for child in element:
        if child.tag == TEXT_H:
            try:
                level = int(child.attrib.get(f"{{{TEXT_NS}}}outline-level", ""))
            except ValueError:
                level = None
            yield Block("h", normal_text(node_text(child)), level)
        elif child.tag == TEXT_P:
            yield Block("li" if in_list else "p", normal_text(node_text(child)))
        elif child.tag in TEXT_LISTS:
            yield from _walk_blocks(child, True)
        elif child.tag in TEXT_SECTIONS:
            yield from _walk_blocks(child, in_list)


def blocks(content: bytes | str) -> list[Block]:
    """A text document's headings, paragraphs and list items in order (table cells are not blocks; see plain_text)."""
    body = _root(content).find(f".//{{{OFFICE_NS}}}body/{{{OFFICE_NS}}}text")
    return list(_walk_blocks(body, False)) if body is not None else []


def links(content: bytes | str) -> list[tuple[str, str]]:
    """Every hyperlink of a text document as (the text shown, the address it points to), in document order."""
    return [(normal_text(node_text(a)), a.attrib[f"{{{XLINK_NS}}}href"])
            for a in _root(content).iter(TEXT_A) if f"{{{XLINK_NS}}}href" in a.attrib]


def plain_text(content: bytes | str) -> str:
    """All the text of a text document, one heading or paragraph per line, anywhere in the body (tables included)."""
    body = _root(content).find(f".//{{{OFFICE_NS}}}body/{{{OFFICE_NS}}}text")
    if body is None:
        return ""
    return "\n".join(normal_text(node_text(node)) for node in body.iter() if node.tag in (TEXT_H, TEXT_P))
