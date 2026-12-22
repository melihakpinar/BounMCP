"""Parser for the final (and E / excuse) exam schedule at /buis/General/CourseFinalProgram.aspx."""

from __future__ import annotations

import re
from datetime import datetime

from selectolax.lexbor import LexborHTMLParser

from bounmcp.ingest.text import cell_text
from bounmcp.models import COURSE_CODE, ExamRow, normalize_code

_TERM = re.compile(r"\d{4}/\d{4}-[123]")
_DATE = re.compile(r"^(\d{1,2}/\d{1,2}/\d{4})")
_SLOT = re.compile(r"^SLOT (\d+) \((\d\d:\d\d-\d\d:\d\d)\)")  # the hours differ between finals and excuse exams
_WHO = re.compile(r"^(?P<name>.*?)\s*\((?P<enrolled>\d+)\)$")


class FinalsLayoutError(ValueError):
    """The page is not the exam schedule this parser was written for."""


def parse_finals(html: str) -> tuple[str, list[ExamRow]]:
    """(term, rows). Headings carry the state: an h2 date, then an h2 'SLOT n', then its table."""
    tree = LexborHTMLParser(html)
    title = tree.css_first("h1")
    term = _TERM.search(cell_text(title)) if title else None
    if term is None:
        raise FinalsLayoutError("no 'YYYY/YYYY-N' term in the page heading")
    date = slot = time = None
    rows: list[ExamRow] = []
    for node in tree.css("h2, tr"):
        text = cell_text(node)
        if node.tag == "h2":
            if m := _DATE.match(text):
                date, slot = datetime.strptime(m.group(1), "%d/%m/%Y").date(), None
            elif m := _SLOT.match(text):
                slot, time = int(m.group(1)), m.group(2)
            elif text.upper().startswith("SLOT"):
                raise FinalsLayoutError(f"unreadable slot heading: {text!r}")
            continue
        cells = [cell_text(td) for td in node.css("td")]
        if len(cells) < 3:
            continue
        code = normalize_code(cells[0])
        if date is None or slot is None or not COURSE_CODE.match(code):
            raise FinalsLayoutError(f"exam row without date, slot or course code: {cells}")
        who = _WHO.match(cells[1])
        rows.append(
            ExamRow(
                code=code, date=date, slot=slot, time=time, room=cells[2],
                instructor=who.group("name") if who else cells[1],
                enrolled=int(who.group("enrolled")) if who else None,
            )
        )
    return term.group(0), rows
