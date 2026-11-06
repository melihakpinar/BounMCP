"""Parse /scripts/quotasearch.asp: classroom capacity and departmental quota rows."""

from __future__ import annotations

import re

from selectolax.lexbor import LexborHTMLParser

from bounmcp.models import Quota, QuotaRow

_CAPACITY = re.compile(r"Max\.\s*Classroom Capacity:</b>\s*(\d+)")
_RESTRICTION = re.compile(r"This course is (not open|open only) for the (.*?) departments?\.", re.S)
_NOT_FOUND = "No Such Course In This Semester"


def _split_departments(blob: str) -> list[str]:
    parts = [re.sub(r"\s+", " ", p).strip() for p in blob.split(",")]
    out: list[str] = []
    for p in parts:
        p = re.sub(r"^and\s+", "", p)
        if p:
            out.append(p)
    return out


def _quota_value(cell: str) -> int | str:
    cell = cell.strip()
    return int(cell) if cell.isdigit() else cell


def parse_quota(text: str, *, code: str, section: str, term: str) -> Quota:
    if _NOT_FOUND in text:
        return Quota(
            code=code, section=section, term=term, capacity=None,
            open_only_for=[], not_open_for=[], rows=[], found=False,
        )
    cap = _CAPACITY.search(text)
    open_only: list[str] = []
    not_open: list[str] = []
    for kind, blob in _RESTRICTION.findall(text):
        (open_only if kind == "open only" else not_open).extend(_split_departments(blob))

    tree = LexborHTMLParser(text)
    rows: list[QuotaRow] = []
    for tr in tree.css("tr.schtd"):
        cells = [
            re.sub(r"\s+", " ", td.text(separator=" ", strip=True).replace("\xa0", " ")).strip()
            for td in tr.css("td")
        ]
        if len(cells) < 4:
            continue
        rows.append(
            QuotaRow(
                department=cells[0],
                status=cells[1],
                quota=_quota_value(cells[2]),
                current=int(cells[3] or 0),
            )
        )
    return Quota(
        code=code, section=section, term=term,
        capacity=int(cap.group(1)) if cap else None,
        open_only_for=open_only, not_open_for=not_open, rows=rows, found=True,
    )
