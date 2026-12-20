from datetime import date

import pytest

from bounmcp.ingest.parse_finals import FinalsLayoutError, parse_finals

from .conftest import fixture_text


def test_rows_carry_date_and_slot_of_their_heading():
    term, rows = parse_finals(fixture_text("finals.html", "utf-8"))
    assert term == "2026/2027-1"
    assert rows[0].model_dump() == {
        "code": "ARB101", "date": date(2026, 12, 12), "slot": 1, "time": "09:00-12:00", "instructor": "EMİN", "enrolled": 22, "room": "NH102"}
    assert {r.date for r in rows} == {date(2026, 12, 12), date(2026, 12, 13)}
    assert {r.slot for r in rows} == {1, 2, 3, 4}
    assert next(r for r in rows if r.code == "ARM101").room == ""


def test_unreadable_slot_heading_is_not_skipped():
    html = fixture_text("finals.html", "utf-8").replace("SLOT 2 (", "SLOT 2 (at ")
    with pytest.raises(FinalsLayoutError, match="slot heading"):
        parse_finals(html)


def test_other_page_is_rejected():
    with pytest.raises(FinalsLayoutError):
        parse_finals("<html><h1>Warning!</h1></html>")
