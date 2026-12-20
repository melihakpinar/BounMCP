"""Structured results returned by the MCP tools."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from bounmcp.models import PrereqCondition, QuotaRow
from bounmcp.schedule import Eligibility, Pattern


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
    exam_slot: int | None = Field(description="Final exam slot 1-4; the hours depend on the day, see boun_get_final_exam")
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
    hss_elective: bool | None = Field(
        description="Whether the course is on the university's HSS elective list; None when the list is not ingested"
    )


class Conflict(BaseModel):
    a: str
    b: str
    day: str
    slot: int
    kind_a: str = Field(description="Meeting type of a in this slot: 'LEC', 'LAB 1', 'PS 2' ...")
    kind_b: str
    avoidable: bool = Field(description="True when choosing another LAB/PS group (see `groups`) removes this overlap")


class FinalClash(BaseModel):
    a: str
    b: str
    date: str
    slot: int


class ConflictReport(BaseModel):
    term: str
    sections: list[str]
    conflict_hours: int = Field(
        description="Hours with two or more meetings after picking the best LAB/PS group of every section "
        "(a student attends one group)"
    )
    groups: list[str] = Field(description="The LAB/PS groups to register for to reach conflict_hours, e.g. 'CMPE443.01 LAB 2'")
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
    pattern: Pattern = Field(
        description="Over the last three fall and spring terms in the database; 'unknown' when there is too little history"
    )
    terms_checked: list[str] = Field(description="Every ingested term. A term missing from `terms` means 'not offered', unless only some departments were ingested for it")


class CurriculumSlot(BaseModel):
    code: str | None = Field(description="Fixed course, or null for an elective slot")
    pool: str | None = Field(description="Elective pool that fills (or may replace) this slot, e.g. 'HSS'; see `pools`")
    title: str
    credits: str
    ects: str
    prerequisites: list[str]
    accepts: list[str] = Field(description="Courses that officially replace `code`")
    note: str | None


class CurriculumSemester(BaseModel):
    number: int
    slots: list[CurriculumSlot]


class PoolInfo(BaseModel):
    pool: str
    title: str
    slots: int = Field(description="How many courses the curriculum requires from this pool")
    note: str
    source_url: str


class CurriculumReport(BaseModel):
    department: str
    version: str
    title: str
    source_url: str
    retrieved: str = Field(description="Date the department page was read")
    semesters: list[CurriculumSemester]
    pools: list[PoolInfo]
    notes: list[str]


class FilledSlot(BaseModel):
    semester: int
    slot: str = Field(description="Course code or elective pool of the curriculum slot")
    course: str = Field(description="Passed course that fills it")


class CourseOption(BaseModel):
    code: str
    offered: bool = Field(description="Has a section in `term`")
    usually_offered: Pattern
    prerequisites_met: bool | None = Field(
        description="Course prerequisites only, against `taken`; None when nothing is recorded for the course"
    )
    missing: list[str]
    conditions: str | None = Field(description="Rules that were not checked (GPA, standing, consent) or on which the sources disagree")


class RemainingCourse(BaseModel):
    semester: int
    code: str
    title: str
    credits: str
    ects: str
    options: list[CourseOption] = Field(description="The course and its official replacements; any one is enough")
    can_take_now: bool = Field(description="Some option is offered in `term` and no prerequisite course is missing")
    note: str | None


class RemainingElective(BaseModel):
    pool: str
    title: str
    count: int
    semesters: list[int]
    note: str


class RemainingCourses(BaseModel):
    department: str
    version: str
    term: str
    slots_total: int
    slots_filled: int
    required: list[RemainingCourse]
    electives: list[RemainingElective]
    completed: list[FilledSlot]
    not_counted: list[str] = Field(description="Passed courses that fill no slot of this curriculum")
    note: str


class ElectiveSection(BaseModel):
    section: str
    instructor: str
    times: list[str] = Field(description="Weekly meetings, e.g. 'T 13:00-14:50 NH 204' or 'PS 1 F 10:00-10:50'")
    exam_date: str | None
    exam_slot: int | None
    registration: Eligibility = Field(
        description="For the given department: 'open', 'consent' (instructor consent needed) or 'unknown'"
    )
    groups: list[str] = Field(
        description="One choice of LAB/PS groups, for this and the current sections, with which nothing is added to the conflicts"
    )


class ElectiveCourse(BaseModel):
    code: str
    name: str
    credits: float | None
    ects: float | None
    description: str | None
    prerequisites_met: bool | None
    prerequisite_note: str | None
    sections: list[ElectiveSection]


class ElectiveOptions(BaseModel):
    term: str
    pool: str
    title: str
    rule: str
    list_source: str | None = Field(description="HSS list PDF the result is based on")
    list_date: str | None
    total: int = Field(description="Matching courses before `limit`")
    hidden_no_quota: int = Field(
        description="Matching courses left out because every section gives quotas only to other departments"
    )
    hidden_unmet_prerequisites: int = Field(description="Matching courses left out because `taken` lacks a prerequisite")
    hidden_conflicts: int = Field(description="Matching courses left out because every section clashes with current_sections")
    courses: list[ElectiveCourse]
    others: list[str] = Field(description="'CODE NAME' of the matching courses beyond `limit`; narrow with `query` for details")


class PlannedSection(BaseModel):
    section: str = Field(description="Section reference, e.g. 'CMPE250.01'")
    name: str
    instructor: str
    credits: float | None
    ects: float | None
    times: list[str] = Field(description="Attended meetings, with the chosen LAB/PS group only")
    exam: str | None = Field(description="Final exam, e.g. '2026-12-18 12:00-15:00'")
    registration: Eligibility
    pool: str | None = Field(description="Elective pool this course was picked for")


class PoolAlternatives(BaseModel):
    pool: str
    picked: str | None = Field(description="Null when no course of the pool fits this plan")
    also_fit: list[str] = Field(description="Other sections of the pool that fit the same plan, as 'CODE.SEC NAME'")


class SemesterPlan(BaseModel):
    sections: list[PlannedSection]
    electives: list[PoolAlternatives]
    credits: float
    ects: float
    conflict_hours: int
    conflicts: list[str] = Field(description="e.g. 'T slot 6 (14:00): CMPE443.01 LAB 1 / ED211.01'")
    groups: list[str] = Field(description="LAB/PS groups to register for")
    final_clashes: list[str]
    left_out: list[str] = Field(description="Requested courses that could not be fitted into this plan")


class ExcludedCourse(BaseModel):
    course: str
    reason: str


class SemesterPlans(BaseModel):
    term: str
    plans: list[SemesterPlan] = Field(description="Best first: most courses, fewest final clashes, fewest conflict hours, least consent")
    excluded: list[ExcludedCourse] = Field(description="Courses that cannot be taken in this term at all, with the reason")
    search_complete: bool = Field(description="False when the search stopped early, so a better plan may exist")
    note: str


class AlternativeSection(BaseModel):
    section: str
    instructor: str
    times: list[str]
    added_conflict_hours: int = Field(description="Extra conflict hours next to current_sections")
    final_clash_with: list[str]
    registration: Eligibility


class AlternativeSections(BaseModel):
    term: str
    section: str
    alternatives: list[AlternativeSection]


class FinalExam(BaseModel):
    section: str
    name: str
    instructor: str
    date: str
    time: str
    rooms: list[str] = Field(description="From the published exam schedule; empty when not announced or not matched")


class FinalExams(BaseModel):
    code: str
    term: str
    exams: list[FinalExam]
    without_exam: list[str] = Field(description="Sections with no final exam date in the data")


class ExamCalendar(BaseModel):
    term: str
    exams: list[FinalExam] = Field(description="In date and time order")
    clashes: list[str]
    busy_days: list[str] = Field(description="Days with two or more exams, e.g. '2026-12-18: 3 exams'")
    without_exam: list[str]


class ExcuseExam(BaseModel):
    code: str
    date: str
    time: str
    instructor: str
    room: str


class ExcuseExams(BaseModel):
    term: str
    exams: list[ExcuseExam]
    note: str


class RoomSlot(BaseModel):
    day: str
    time: str
    section: str
    kind: str
    name: str
    instructor: str


class RoomSchedule(BaseModel):
    term: str
    room: str
    meetings: list[RoomSlot]


class EmptyRooms(BaseModel):
    term: str
    day: str
    time: str
    rooms: list[str]
    note: str


class EctsCourse(BaseModel):
    code: str
    name: str
    name_tr: str | None
    credits: float | None
    ects: float | None
    tul: str | None = Field(description="Weekly theory+practice+lab hours")
    offered: bool


class EctsCatalog(BaseModel):
    term: str
    department: str
    total: int
    courses: list[EctsCourse]


class TaughtCourse(BaseModel):
    code: str
    name: str
    terms: list[str] = Field(description="Ingested terms in which this person taught it, oldest first")
    sections_now: list[str] = Field(description="Sections in `term`, e.g. 'CMPE322.01'; empty when not taught now")


class InstructorInfo(BaseModel):
    instructor: str
    courses: list[TaughtCourse]


class InstructorReport(BaseModel):
    term: str
    terms_checked: list[str]
    instructors: list[InstructorInfo]
    note: str
