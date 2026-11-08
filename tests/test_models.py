from datetime import date

import pytest

from bounmcp.models import Meeting, QuotaRow, Section, normalize_code, parse_decimal, split_course_code


def test_normalize_code_strips_padding_and_case():
    assert normalize_code("EE  212") == "EE212"
    assert normalize_code("cmpe 250") == "CMPE250"


def test_split_course_code():
    assert split_course_code("CMPE362") == ("CMPE", "362")
    assert split_course_code("EE212") == ("EE", "212")
    assert split_course_code("SWE59B") == ("SWE", "59B")
    with pytest.raises(ValueError):
        split_course_code("X1")


def test_parse_decimal_accepts_comma_and_blank():
    assert parse_decimal("3,5") == 3.5
    assert parse_decimal("3.00") == 3.0
    assert parse_decimal(" ") is None


def test_quota_row_accepts_enum_and_int():
    assert QuotaRow(department="ALL", status="ALL", quota="Unlimited", current=363).quota == "Unlimited"
    assert QuotaRow(department="ALL", status="ALL", quota=115, current=115).quota == 115


def test_section_minimal():
    s = Section(
        term="2026/2027-1",
        short_name="CMPE",
        code="CMPE101",
        section="01",
        name="X",
        credits=4,
        ects=6,
        instructor="A",
        exam_date=date(2026, 12, 22),
        exam_slot=3,
        required_for=[],
        departments=[],
        meetings=[Meeting(kind="LEC", idx=1, day="M", slot=1)],
        warnings=[],
    )
    assert s.meetings[0].room == ""
