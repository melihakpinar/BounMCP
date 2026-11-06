"""Parse /scripts/prerequisitecheck.asp.

Semantics (verified against live rows, see below):
- A ``Course | Prerequisite`` table inside the FIRST cell of the outer layout table lists
  ``;``-separated groups, one per row. Within a row any one course suffices (OR); every row
  must be satisfied (AND). Live evidence: CMPE250 -> ``CMPE160;CMPE210;IE201;`` (three
  interchangeable OOP courses), MATH202 -> ``MATH101;MATH131;`` and ``MATH201;MATH221;``.
- The same table inside a LATER cell lists explicit ``A OR B`` alternatives.
- A table whose header contains ``GPA Limit`` carries the six-column condition row.
- A ``Course | Corequisite Course`` table lists corequisites.
- A nonexistent course and a course without prerequisites produce the same
  "not Found" page, so ``found=False`` must not be read as "no such course".

The page HTML is malformed (unclosed ``<font>``, sometimes a missing outer ``<table>``),
so inner tables are located with regexes on the raw text and only their rows are parsed
with a DOM parser.
"""

from __future__ import annotations

import re

from selectolax.lexbor import LexborHTMLParser

from bounmcp.models import PrereqCondition, Prerequisites, normalize_code

_INNER_TABLE = re.compile(r"<table\s+border=1[^>]*>.*?</table>", re.S | re.I)
_SECTION_START = re.compile(r"<a name=(copre|gpa|competency)>", re.I)


def _rows(table_html: str) -> list[list[str]]:
    tree = LexborHTMLParser(table_html)
    out: list[list[str]] = []
    for tr in tree.css("tr"):
        cells = [
            re.sub(r"\s+", " ", td.text(separator=" ", strip=True).replace("\xa0", " ")).strip()
            for td in tr.css("td")
        ]
        if cells:
            out.append(cells)
    return out


def _cell_index(text: str, table_start: int) -> int:
    """How many layout cells were closed between the section anchor and this table.

    0 means the table sits in the first <td> of the layout row (AND-groups),
    1 or more means a later cell (``A OR B`` alternatives).
    """
    anchors = [m.end() for m in _SECTION_START.finditer(text, 0, table_start)]
    start = anchors[-1] if anchors else 0
    gap = text[start:table_start]
    return len(re.findall(r"</td>", gap, re.I))


def _codes(blob: str, sep: str) -> list[str]:
    return [normalize_code(p) for p in blob.split(sep) if p.strip()]


def _yes(cell: str) -> bool:
    return cell.strip().upper() == "YES"


def parse_prerequisites(text: str, *, code: str) -> Prerequisites:
    groups: list[list[str]] = []
    alternatives: list[list[str]] = []
    corequisites: list[str] = []
    conditions: PrereqCondition | None = None

    for m in _INNER_TABLE.finditer(text):
        rows = _rows(m.group(0))
        if not rows:
            continue
        if any("GPA Limit" in " ".join(r) for r in rows[:2]):
            data = [r for r in rows if len(r) >= 6 and r[1].replace(".", "", 1).isdigit()]
            if data:
                r = data[0]
                conditions = PrereqCondition(
                    gpa_limit=float(r[1]),
                    senior=_yes(r[2]),
                    junior=_yes(r[3]),
                    consent_and=_yes(r[4]),
                    consent_or=_yes(r[5]),
                )
            continue
        header = rows[0]
        if len(header) < 2 or header[0] != "Course":
            continue
        data_rows = [r for r in rows[1:] if len(r) >= 2]
        if header[1].startswith("Corequisite"):
            for r in data_rows:
                corequisites.extend(_codes(r[1], ";"))
        elif header[1] == "Prerequisite":
            if _cell_index(text, m.start()) == 0:
                for r in data_rows:
                    group = _codes(r[1], ";")
                    if group:
                        groups.append(group)
            else:
                for r in data_rows:
                    alt = [normalize_code(p) for p in re.split(r"\s+OR\s+", r[1]) if p.strip()]
                    if alt:
                        alternatives.append(alt)

    found = bool(groups or alternatives or corequisites or conditions is not None)
    return Prerequisites(
        code=normalize_code(code),
        groups=groups,
        alternatives=alternatives,
        conditions=conditions,
        corequisites=corequisites,
        found=found,
    )
