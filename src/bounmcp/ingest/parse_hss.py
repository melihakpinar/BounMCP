"""Parser for the university's 'HSS Courses - Full List' PDF (an Excel export).

The table draws row borders but no column borders. Columns start at the same x on every page,
so each row is cropped by its border box and its words are assigned to columns by x position.
"""

from __future__ import annotations

import re
from datetime import date
from pathlib import Path
from typing import Any

import pdfplumber

from bounmcp.models import COURSE_CODE, HssCourse, HssList, normalize_code, parse_decimal

# Left edge (pt) of each column, a few points before the text it holds (lists of November 2026).
_COLUMNS = (("department", 0), ("code", 85), ("name", 145), ("credits", 334), ("ects", 376), ("prereq", 400), ("content", 495))
_HEADER = "CODE"


class HssLayoutError(ValueError):
    """The PDF does not look like the HSS list this parser was written for."""


def _column(x0: float) -> str:
    name = _COLUMNS[0][0]
    for col, left in _COLUMNS:
        if x0 < left:
            break
        name = col
    return name


def _row_cells(page: Any, bbox: tuple[float, float, float, float]) -> dict[str, str]:
    cells: dict[str, list[str]] = {col: [] for col, _ in _COLUMNS}
    for w in page.crop(bbox, strict=False).extract_words():
        cells[_column(w["x0"])].append(w["text"])
    return {col: " ".join(words) for col, words in cells.items()}


def _created(pdf: Any) -> date | None:
    m = re.match(r"D:(\d{4})(\d{2})(\d{2})", str(pdf.metadata.get("CreationDate", "")))
    return date(*(int(g) for g in m.groups())) if m else None


def parse_hss_pdf(path: str | Path) -> HssList:
    courses: dict[str, HssCourse] = {}
    with pdfplumber.open(path) as pdf:
        for number, page in enumerate(pdf.pages, 1):
            for table in page.find_tables():
                for row in table.rows:
                    cells = _row_cells(page, row.bbox)
                    code = normalize_code(cells["code"])
                    if code == _HEADER or not any(cells.values()):
                        continue
                    if not COURSE_CODE.match(code):
                        raise HssLayoutError(f"page {number}: expected a course code, got {cells['code']!r}")
                    courses.setdefault(
                        code,
                        HssCourse(
                            code=code,
                            name=cells["name"],
                            department=cells["department"],
                            credits=parse_decimal(cells["credits"]),
                            ects=parse_decimal(cells["ects"]),
                            prereq_note=cells["prereq"] or None,
                            description=cells["content"] or None,
                        ),
                    )
        created = _created(pdf)
    if not courses:
        raise HssLayoutError("no course rows found")
    return HssList(source=Path(path).name, list_date=created, courses=list(courses.values()))
