"""Structured results returned by the MCP tools."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from bounmcp.models import PrereqCondition, QuotaRow


class DepartmentItem(BaseModel):
    short_name: str = Field(description="Short department code used in course prefixes, e.g. 'CMPE'")
    name: str


class DepartmentList(BaseModel):
    term: str
    count: int
    departments: list[DepartmentItem]


class CourseHit(BaseModel):
    code: str
    section: str
    name: str
    instructor: str
    credits: float | None
    ects: float | None
    short_name: str


class SearchResult(BaseModel):
    term: str
    total: int = Field(description="Number of hits returned (capped by limit)")
    courses: list[CourseHit]


class MeetingOut(BaseModel):
    kind: Literal["LEC", "PS", "LAB"]
    day: str = Field(description="M, T, W, Th or F")
    slot: int = Field(description="Lecture slot 1-14; slot n runs (8+n):00 to (8+n):50")
    start: str
    end: str
    room: str


class SectionDetail(BaseModel):
    section: str
    instructor: str
    credits: float | None
    ects: float | None
    meetings: list[MeetingOut]
    exam_date: str | None = Field(description="ISO date of the final exam, if scheduled")
    exam_slot: int | None = Field(description="Final exam slot 1-4 (3-hour blocks from 09:00)")
    required_for: list[str] = Field(description="Departments that must take this section")
    warnings: list[str]


class CatalogInfo(BaseModel):
    name: str
    name_tr: str | None
    credits: float | None
    ects: float | None
    tul: str | None = Field(description="Weekly theory+practice+lab hours, e.g. '3+2+0'")
    bolum_kod: int | None
    syllabus_id: int | None


class CourseDetails(BaseModel):
    code: str
    name: str
    term: str
    catalog: CatalogInfo | None
    sections: list[SectionDetail]


class Conflict(BaseModel):
    a: str
    b: str
    day: str
    slot: int
    kind_a: str = Field(description="Meeting type of a in this slot: 'LEC', 'LAB 1', 'PS 2' ...")
    kind_b: str


class FinalClash(BaseModel):
    a: str
    b: str
    date: str
    slot: int


class ConflictReport(BaseModel):
    term: str
    sections: list[str]
    conflict_hours: int = Field(
        description="Number of (day, slot) cells with two or more meetings. Every LAB/PS group of a "
        "section is counted; a student attends only one group, so check kind_a/kind_b before "
        "treating a lab clash as unavoidable."
    )
    conflicts: list[Conflict]
    final_clashes: list[FinalClash]
    ok: bool = Field(description="True when conflict_hours is at most 2 (the usual advisor limit)")


class PrereqReport(BaseModel):
    code: str
    found: bool
    groups: list[list[str]] = Field(description="For each inner list at least one course must be taken; all lists are required")
    alternatives: list[list[str]] = Field(description="Same rule as groups, written as 'A OR B' in the registration system")
    corequisites: list[str]
    conditions: PrereqCondition | None = Field(description="GPA / standing / consent rules; not checked by `satisfied`")
    satisfied: bool | None = Field(
        description="Whether `taken` covers every row of groups and alternatives. Course prerequisites only; "
        "`conditions` (GPA, standing, consent) must be checked separately. None when no data exists."
    )
    missing: list[str]
    note: str


class QuotaReport(BaseModel):
    code: str
    section: str
    term: str
    capacity: int | None
    open_only_for: list[str]
    not_open_for: list[str]
    rows: list[QuotaRow]
    consent_required: bool
    scraped_at: str


class TermOffering(BaseModel):
    term: str
    sections: int
    instructors: list[str]


class OfferingHistory(BaseModel):
    code: str
    terms: list[TermOffering]
    pattern: Literal["every term", "fall only", "spring only", "irregular", "unknown"]
