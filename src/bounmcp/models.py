"""Typed records shared by the ingest layer, the database and the MCP tools."""

from __future__ import annotations

import re
from datetime import date
from typing import Literal

from pydantic import BaseModel, Field

Day = Literal["M", "T", "W", "Th", "F", "St", "Su"]
MeetingKind = Literal["LEC", "PS", "LAB"]
QuotaValue = int | Literal["Unlimited", "Consent Of Instructor"]


# Canonical course-code shape. Every other code regex in the package is built from these two parts.
CODE_PREFIX = r"[A-Z]{2,4}"  # department part: 'EE', 'CMPE'
CODE_NUMBER = r"[A-Z0-9]{3}"  # course part: '250', '59B'
COURSE_CODE = re.compile(rf"^(?P<prefix>{CODE_PREFIX})(?P<number>{CODE_NUMBER})$")


def normalize_code(raw: str) -> str:
    """'EE  212' -> 'EE212', 'cmpe 250' -> 'CMPE250'."""
    return re.sub(r"\s+", "", raw).upper()


def split_course_code(code: str) -> tuple[str, str]:
    """'CMPE362' -> ('CMPE', '362'); 'SWE59B' -> ('SWE', '59B')."""
    m = COURSE_CODE.match(code)
    if m is None:
        raise ValueError(f"not a course code: {code!r}")
    return m.group("prefix"), m.group("number")


def parse_decimal(s: str | None) -> float | None:
    """Accept '3,5', '3.00' and blanks (registration pages use comma decimals)."""
    if s is None:
        return None
    s = s.strip()
    if not s:
        return None
    return float(s.replace(",", "."))


class Meeting(BaseModel):
    kind: MeetingKind
    idx: int = Field(ge=1)
    day: Day
    slot: int = Field(ge=1, le=14)
    room: str = ""


class Section(BaseModel):
    term: str
    short_name: str
    code: str
    section: str
    name: str
    credits: float | None
    ects: float | None
    instructor: str
    exam_date: date | None
    exam_slot: int | None
    required_for: list[str]
    departments: list[str]
    meetings: list[Meeting]
    warnings: list[str]


class Department(BaseModel):
    short_name: str
    name: str


class QuotaRow(BaseModel):
    department: str
    status: str
    quota: QuotaValue
    current: int


class Quota(BaseModel):
    code: str
    section: str
    term: str
    capacity: int | None
    open_only_for: list[str]
    not_open_for: list[str]
    rows: list[QuotaRow]
    found: bool


class PrereqCondition(BaseModel):
    gpa_limit: float
    senior: bool
    junior: bool
    consent_and: bool
    consent_or: bool


class Prerequisites(BaseModel):
    """Registration-system prerequisite rules.

    ``groups``: one entry per table row; a row like ``MATH101;MATH131;`` means any ONE of the
    listed courses satisfies that row, and EVERY row must be satisfied (verified live on
    CMPE250 = ``CMPE160;CMPE210;IE201;`` and MATH202 = two rows).
    ``alternatives``: rows written as ``A OR B`` in the right-hand table; same any-one rule.
    """

    code: str
    groups: list[list[str]]
    alternatives: list[list[str]]
    conditions: PrereqCondition | None
    corequisites: list[str]
    found: bool


class CatalogCourse(BaseModel):
    code: str
    name: str
    name_tr: str | None
    credits: float | None
    ects: float | None
    tul: str | None
    bolum_kod: int | None
    syllabus_id: int | None


class HssCourse(BaseModel):
    """One row of the university's Humanities and Social Sciences elective list."""

    code: str
    name: str
    department: str
    credits: float | None
    ects: float | None
    prereq_note: str | None
    description: str | None


class HssList(BaseModel):
    source: str
    list_date: date | None
    courses: list[HssCourse]


class ExamRow(BaseModel):
    """One line of the published exam schedule; a course has one line per instructor."""

    code: str
    date: date
    slot: int
    time: str  # '09:00-12:00', as printed in the slot heading
    instructor: str  # surname as printed
    enrolled: int | None
    room: str
