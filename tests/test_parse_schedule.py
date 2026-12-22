import re
from datetime import date

import pytest

from bounmcp.ingest.parse_schedule import (
    ScheduleFallback,
    parse_schedule,
    split_days,
    split_hours,
)

from .conftest import fixture_text


def _cmpe_current():
    return parse_schedule(
        fixture_text("sch_cmpe.html"), expected_term="2026/2027-1", expected_short_name="CMPE"
    )


def test_split_hours_cases():
    assert split_hours("123", 3) == ([1, 2, 3], False)
    assert split_hours("8910", 3) == ([8, 9, 10], False)
    assert split_hours("1212", 4) == ([1, 2, 1, 2], False)
    assert split_hours("9104", 3) == ([9, 10, 4], False)
    assert split_hours("110", 2) == ([1, 10], False)
    slots, amb = split_hours("1112", 3)
    assert amb is True and slots in ([11, 1, 2], [1, 11, 2], [1, 1, 12])


def test_split_hours_rejects_impossible_string():
    with pytest.raises(ValueError):
        split_hours("1", 2)


def test_split_days():
    assert split_days("TThTh") == ["T", "Th", "Th"]
    assert split_days("MMTTWWThTh") == ["M", "M", "T", "T", "W", "W", "Th", "Th"]
    assert split_days("TBA") == []


def test_parse_current_term_cmpe():
    secs = _cmpe_current()
    assert len(secs) == 98
    s = next(x for x in secs if x.code == "CMPE101" and x.section == "01")
    assert s.short_name == "CMPE" and s.term == "2026/2027-1"
    assert s.name == "INTRODUCTION TO COMPUTER SCIENCE" and s.credits == 4 and s.ects == 6
    assert s.instructor == "ARZUCAN ÖZGÜR TÜRKMEN"
    assert s.exam_date == date(2026, 12, 22) and s.exam_slot == 3
    lec = [m for m in s.meetings if m.kind == "LEC"]
    assert [(m.day, m.slot, m.room) for m in lec] == [("M", 1, "BM A2"), ("M", 2, "BM A2"), ("T", 3, "BM A2")]
    labs = [m for m in s.meetings if m.kind == "LAB"]
    assert len(labs) == 4 and {m.idx for m in labs} == {1, 2}
    assert all((m.day, m.slot, m.room) in {("F", 3, "BM A4"), ("F", 4, "BM A4")} for m in labs)


def test_required_for_is_split():
    secs = _cmpe_current()
    s = next(x for x in secs if x.code == "CMPE150" and x.section == "01")
    assert s.required_for == ["ME"]


def test_lab_without_rooms_still_has_meetings():
    secs = _cmpe_current()
    s = next(x for x in secs if x.code == "CMPE150" and x.section == "02")
    lab_no_room = [m for m in s.meetings if m.kind == "LAB" and m.room == ""]
    assert [(m.day, m.slot) for m in lab_no_room] == [("W", 3), ("W", 4), ("W", 5)]
    ps = [m for m in s.meetings if m.kind == "PS"]
    assert [(m.day, m.slot, m.room) for m in ps] == [("M", 8, "NH 401")]


def test_past_term_without_quota_column():
    secs = parse_schedule(
        fixture_text("sch_cmpe_2025_2.html"), expected_term="2025/2026-2", expected_short_name="CMPE"
    )
    assert len(secs) == 95 and all(s.instructor for s in secs)


def test_tba_rows_have_no_meetings():
    secs = parse_schedule(
        fixture_text("sch_cmpe_2015.html"), expected_term="2015/2016-1", expected_short_name="CMPE"
    )
    assert any(s.meetings == [] for s in secs)


def test_fallback_term_is_rejected():
    with pytest.raises(ScheduleFallback):
        parse_schedule(
            fixture_text("sch_cmpe_badterm.html"), expected_term="2026-2027-1", expected_short_name="CMPE"
        )


def test_empty_page_returns_empty_list():
    assert (
        parse_schedule(
            fixture_text("sch_cmpe_nobolum.html"), expected_term="2026/2027-1", expected_short_name="CMPE"
        )
        == []
    )


def test_surplus_rooms_do_not_break_the_page():
    """Seen on the 2023/2024-2 CET page: 10 rooms for 4 meetings used to abort the whole department."""
    html = fixture_text("sch_cmpe.html")
    normal = _cmpe_current()
    first = normal[0]
    rooms = [m.room for m in first.meetings if m.kind == "LEC"]
    span = re.search(r"<span[^>]*onclick[^>]*>.*?</span>", html, re.S).group(0)
    broken = html.replace(span, span * 5, 1)
    assert broken != html
    sections = parse_schedule(broken, expected_term="2026/2027-1", expected_short_name="CMPE")
    assert len(sections) == len(normal)
    assert len([m for m in sections[0].meetings if m.kind == "LEC"]) == len(rooms)
    assert any("rooms for" in w for s in sections for w in s.warnings)
