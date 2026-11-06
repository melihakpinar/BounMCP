"""Parse /scripts/sch.asp (course schedule) pages into Section records.

Live-verified facts this parser relies on (see research notes, Q2):
- Header row is ``tr.schtitle``; data rows are ``tr.schtd`` / ``tr.schtd2``; LAB and P.S.
  continuation rows carry the extra class ``labps`` and an empty code cell.
- The ``Quota`` column exists only in the current term, so columns are mapped by label.
- ``Days`` is a run of tokens (``Th`` is two characters); ``Hours`` is the slot numbers
  concatenated without separators, one per day token.
- An unknown ``donem`` silently returns the current term: the ``Semester :`` cell is checked.
"""

from __future__ import annotations

import re
from datetime import date, datetime
from itertools import product

from selectolax.lexbor import LexborHTMLParser, LexborNode

from bounmcp.models import Meeting, Section, normalize_code, parse_decimal


class ScheduleFallback(ValueError):
    """The page reports a different term than requested (silent server fallback)."""


class LayoutError(ValueError):
    """The page layout does not match the known sch.asp structure."""


_SEMESTER = re.compile(r"Semester\s*:\s*</td>\s*<td[^>]*>\s*([^<\s]+)")
_DAY_TOKEN = re.compile(r"Th|M|T|W|F|St|Su")
_CODE_SEC = re.compile(r"^(?P<code>[A-Z]{2,4}\s*[A-Z0-9]{3})\.(?P<sec>\d{2})$")

# header label prefix -> internal key
_COLUMNS = {
    "Code.Sec": "code_sec",
    "Name": "name",
    "Cr.": "credits",
    "Ects": "ects",
    "Instr.": "instructor",
    "Days": "days",
    "Hours": "hours",
    "Rooms": "rooms",
    "Exam": "exam",
    "Sl.": "exam_slot",
    "Required for": "required_for",
    "Departments": "departments",
}


def split_days(days: str) -> list[str]:
    """'TThTh' -> ['T', 'Th', 'Th']; 'TBA' -> []."""
    if days.strip().upper() == "TBA":
        return []
    return _DAY_TOKEN.findall(days)


def split_hours(hours: str, n: int) -> tuple[list[int], bool]:
    """Split the digit run into exactly ``n`` slots in 1..14.

    Returns (slots, ambiguous). When several splits fit, prefer the one with the most
    single-digit tokens (same-day slots on these pages run consecutively, so a 2-digit
    token is the rarer reading), then the lexicographically smallest.
    """
    if not hours.isdigit() or n <= 0:
        raise ValueError(f"cannot split hours {hours!r} into {n} slots")
    candidates: list[list[int]] = []
    for widths in product((1, 2), repeat=n):
        if sum(widths) != len(hours):
            continue
        pos = 0
        slots: list[int] = []
        ok = True
        for w in widths:
            tok = hours[pos : pos + w]
            pos += w
            if tok[0] == "0" or not 1 <= int(tok) <= 14:
                ok = False
                break
            slots.append(int(tok))
        if ok:
            candidates.append(slots)
    if not candidates:
        raise ValueError(f"cannot split hours {hours!r} into {n} slots")
    candidates.sort(key=lambda s: (-sum(1 for x in s if x < 10), s))
    return candidates[0], len(candidates) > 1


def _text(node: LexborNode) -> str:
    return re.sub(r"\s+", " ", node.text(separator=" ", strip=True).replace("\xa0", " ")).strip()


def _rooms(td: LexborNode) -> list[str]:
    return [_text(span) for span in td.css("span[onclick]")]


def _list(cell: str) -> list[str]:
    return [x.strip() for x in cell.split(",") if x.strip()]


def _exam_date(cell: str) -> date | None:
    cell = cell.strip()
    if not cell:
        return None
    return datetime.strptime(cell, "%d.%m.%Y").date()


def _exam_slot(cell: str) -> int | None:
    cell = cell.strip()
    if not cell or cell == "0":
        return None
    return int(cell)


def parse_schedule(text: str, *, expected_term: str, expected_kisaadi: str) -> list[Section]:
    tree = LexborHTMLParser(text)
    header = tree.css_first("tr.schtitle")
    if header is None:
        # Wrong kisaadi/bolum pair or missing params: the server returns a bare page.
        return []
    m = _SEMESTER.search(text)
    if m is None:
        raise LayoutError("Semester cell missing")
    if m.group(1) != expected_term:
        raise ScheduleFallback(f"requested {expected_term}, page shows {m.group(1)}")

    labels = [_text(td) for td in header.css("td")]
    col: dict[str, int] = {}
    for label, key in _COLUMNS.items():
        idx = next((i for i, l in enumerate(labels) if l.startswith(label)), None)
        if idx is None:
            raise LayoutError(f"column {label!r} missing; header was {labels}")
        col[key] = idx

    sections: list[Section] = []
    current: Section | None = None
    counters: dict[str, int] = {}

    for tr in tree.css("tr.schtd, tr.schtd2"):
        tds = tr.css("td")
        if len(tds) < len(labels):
            continue
        cells = [_text(td) for td in tds]
        classes = tr.attributes.get("class") or ""
        is_continuation = "labps" in classes or not cells[col["code_sec"]]

        if not is_continuation:
            cm = _CODE_SEC.match(cells[col["code_sec"]])
            if cm is None:
                raise LayoutError(f"unexpected Code.Sec {cells[col['code_sec']]!r}")
            current = Section(
                term=expected_term,
                kisaadi=expected_kisaadi,
                code=normalize_code(cm.group("code")),
                section=cm.group("sec"),
                name=cells[col["name"]],
                credits=parse_decimal(cells[col["credits"]]),
                ects=parse_decimal(cells[col["ects"]]),
                instructor=cells[col["instructor"]],
                exam_date=_exam_date(cells[col["exam"]]),
                exam_slot=_exam_slot(cells[col["exam_slot"]]),
                required_for=_list(cells[col["required_for"]]),
                departments=_list(cells[col["departments"]]),
                meetings=[],
                warnings=[],
            )
            sections.append(current)
            counters = {}
            kind, idx = "LEC", 1
        else:
            if current is None:
                raise LayoutError("continuation row before any section row")
            kind = {"LAB": "LAB", "P.S.": "PS"}.get(cells[col["name"]], "LAB")
            counters[kind] = counters.get(kind, 0) + 1
            idx = counters[kind]

        days = split_days(cells[col["days"]])
        if not days:
            continue
        hours = cells[col["hours"]]
        try:
            slots, ambiguous = split_hours(hours, len(days))
        except ValueError as e:
            current.warnings.append(str(e))
            continue
        if ambiguous:
            current.warnings.append(f"ambiguous hours {hours!r} for days {cells[col['days']]!r}")
        rooms = _rooms(tds[col["rooms"]])
        if rooms and len(rooms) != len(days):
            current.warnings.append(f"{len(rooms)} rooms for {len(days)} meetings")
        rooms += [""] * (len(days) - len(rooms))
        current.meetings.extend(
            Meeting(kind=kind, idx=idx, day=d, slot=s, room=r)
            for d, s, r in zip(days, slots, rooms, strict=False)
        )
    return sections
