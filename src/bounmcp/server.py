"""BounMCP: MCP server exposing the ingested Boğaziçi course data as read-only tools.

This module holds the course information tools and the entry points; the planning and the exam and
room tools register themselves on the same server when their modules are imported.
"""

from __future__ import annotations

import logging
import os
import re
import sys
from collections import defaultdict
from itertools import combinations
from typing import Annotated, Literal

from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import Field
from starlette.requests import Request
from starlette.responses import PlainTextResponse

from bounmcp import db, tools_campus, tools_planning  # noqa: F401  (registers their tools)
from bounmcp.app import (
    READ_ONLY,
    AppState,
    condition_notes,
    get_conn,
    load_section,
    mcp,
    missing_prereqs,
    parse_section_ref,
    resolve_term,
    slot_time,
)
from bounmcp.models import PrereqCondition, QuotaRow, normalize_code
from bounmcp.schedule import MAX_CONFLICT_HOURS, best_timetable, cell_key, final_clashes, offering_pattern
from bounmcp.tools_models import (
    CatalogInfo,
    Conflict,
    ConflictReport,
    CourseDetails,
    CourseHit,
    DepartmentItem,
    DepartmentList,
    EctsCatalog,
    EctsCourse,
    FinalClash,
    InstructorInfo,
    InstructorReport,
    MeetingOut,
    OfferingHistory,
    PrereqReport,
    QuotaReport,
    SearchResult,
    SectionDetail,
    TaughtCourse,
    TermOffering,
)


def _section_detail(s: dict) -> SectionDetail:
    return SectionDetail(
        section=s["section"],
        instructor=s["instructor"],
        credits=s["credits"],
        ects=s["ects"],
        meetings=[meeting_out(m) for m in s["meetings"]],
        exam_date=s["exam_date"],
        exam_slot=s["exam_slot"],
        required_for=s["required_for"],
        warnings=s["warnings"],
    )


def meeting_out(m: dict) -> MeetingOut:
    start, end = slot_time(m["slot"])
    return MeetingOut(kind=m["kind"], day=m["day"], slot=m["slot"], start=start, end=end, room=m["room"])


def _unknown_course(code: str, term: str) -> ToolError:
    return ToolError(
        f"No sections of {code!r} in term {term}. Use boun_search_courses to find the right code, "
        "or pass another term."
    )


# ------------------------------------------------------------------ tools


@mcp.tool(title="List departments", annotations=READ_ONLY)
async def boun_list_departments(
    ctx: Context[AppState],
    term: Annotated[str | None, Field(description="Term like '2026/2027-1'; defaults to the latest ingested term")] = None,
) -> DepartmentList:
    """List department short names (course-code prefixes such as CMPE) and full names that offer courses in a term."""
    conn = get_conn(ctx)
    term = resolve_term(conn, term)
    rows = db.list_departments(conn, term)
    return DepartmentList(term=term, count=len(rows), departments=[DepartmentItem(**r) for r in rows])


@mcp.tool(title="Search courses", annotations=READ_ONLY)
async def boun_search_courses(
    ctx: Context[AppState],
    query: Annotated[str, Field(description="Words from the course code, name or instructor, e.g. 'data structures', 'cmpe25', 'özgür'")],
    term: Annotated[str | None, Field(description="Term like '2026/2027-1'; defaults to the latest ingested term")] = None,
    department: Annotated[str | None, Field(description="Restrict to a department code such as 'CMPE'")] = None,
    limit: Annotated[int, Field(ge=1, le=50, description="Maximum sections to return")] = 10,
) -> SearchResult:
    """Full-text search over offered sections by code, instructor, and English or Turkish course name
    (diacritics and case are ignored; all words must match). Returns one row per section;
    call boun_get_course_details for meeting times."""
    conn = get_conn(ctx)
    term = resolve_term(conn, term)
    dept = department.strip().upper() if department else None
    hits = db.search_sections(conn, query, term, dept, limit)
    return SearchResult(term=term, total=len(hits), courses=[CourseHit(**h) for h in hits])


@mcp.tool(title="Get course details", annotations=READ_ONLY)
async def boun_get_course_details(
    ctx: Context[AppState],
    code: Annotated[str, Field(description="Course code, e.g. 'CMPE250' (spaces and case are ignored)")],
    term: Annotated[str | None, Field(description="Term like '2026/2027-1'; defaults to the latest ingested term")] = None,
) -> CourseDetails:
    """All sections of a course in a term with instructors, weekly meetings (day, slot, time, room),
    final exam date/slot, plus catalog info (Turkish name, ECTS, weekly hour split) when known."""
    conn = get_conn(ctx)
    term = resolve_term(conn, term)
    code = normalize_code(code)
    sections = db.get_sections(conn, code, term)
    catalog = db.get_catalog_course(conn, code)
    if not sections and catalog is None:
        raise _unknown_course(code, term)
    name = sections[0]["name"] if sections else catalog["name"]
    return CourseDetails(
        code=code,
        name=name,
        term=term,
        catalog=CatalogInfo(**{k: v for k, v in catalog.items() if k != "code"}) if catalog else None,
        sections=[_section_detail(s) for s in sections],
        hss_elective=(code in hss) if (hss := db.hss_courses(conn)) else None,
    )


@mcp.tool(title="Check schedule conflicts", annotations=READ_ONLY)
async def boun_check_schedule_conflicts(
    ctx: Context[AppState],
    sections: Annotated[list[str], Field(min_length=2, max_length=12, description="Section references like ['CMPE250.01', 'MATH201.02']")],
    term: Annotated[str | None, Field(description="Term like '2026/2027-1'; defaults to the latest ingested term")] = None,
) -> ConflictReport:
    """Count weekly time-slot overlaps and final exam clashes between the given sections.
    A student attends one LAB / PS group of a section, so the best groups are chosen first and
    overlaps with other groups are marked avoidable. Advisors normally allow at most 2 conflicting
    hours."""
    conn = get_conn(ctx)
    term = resolve_term(conn, term)
    refs = list(dict.fromkeys(parse_section_ref(r) for r in sections))
    if len(refs) < 2:
        raise ToolError("Give at least two distinct section references, e.g. ['CMPE250.01', 'MATH201.02'].")
    sects = [load_section(conn, f"{code}.{sec}", term) for code, sec in refs]
    best = best_timetable(sects)
    cells: dict[tuple[str, int], dict[str, list[str]]] = defaultdict(dict)  # cell -> section -> meeting kinds
    for s in sects:
        for m in s.row["meetings"]:
            kind = m["kind"] if m["kind"] == "LEC" else f"{m['kind']} {m['idx']}"
            cells[(m["day"], m["slot"])].setdefault(s.ref, []).append(kind)

    parallel = {label for s in sects for choice in s.choices for label in choice}

    def met(cell: tuple[str, int], ref: str) -> tuple[str, bool]:
        """The section's meeting in a cell and whether the student attends it: the chosen group before the others."""
        kinds = cells[cell][ref]
        for kind in kinds:
            label = f"{ref} {kind}"
            if (label if label in parallel else ref) in best.conflicts.get(cell, []):
                return kind, True
        return kinds[0], False

    conflicts = []
    for cell, who in sorted(cells.items(), key=lambda kv: cell_key(kv[0])):
        for a, b in combinations(who, 2):
            (kind_a, attends_a), (kind_b, attends_b) = met(cell, a), met(cell, b)
            conflicts.append(
                Conflict(a=a, b=b, day=cell[0], slot=cell[1], kind_a=kind_a, kind_b=kind_b, avoidable=not (attends_a and attends_b))
            )
    return ConflictReport(
        term=term,
        sections=[s.ref for s in sects],
        conflict_hours=best.conflict_hours,
        groups=best.groups,
        conflicts=conflicts,
        final_clashes=[FinalClash(a=a, b=b, date=e[0], slot=e[1]) for a, b, e in final_clashes(sects)],
        ok=best.conflict_hours <= MAX_CONFLICT_HOURS,
    )


@mcp.tool(title="Check prerequisites", annotations=READ_ONLY)
async def boun_check_prerequisites(
    ctx: Context[AppState],
    code: Annotated[str, Field(description="Course code, e.g. 'MATH202'")],
    taken: Annotated[
        list[str], Field(default_factory=list, description="Courses the student has passed, e.g. ['MATH101', 'MATH131']")
    ],
) -> PrereqReport:
    """Explain a course's prerequisite rules from the registration system and, given the courses
    already taken, say whether they are met. Each row in `groups`/`alternatives` is satisfied by
    any one of its courses; all rows must be satisfied."""
    conn = get_conn(ctx)
    code = normalize_code(code)
    p = db.get_prerequisites(conn, code)
    if p is None:
        known = db.get_catalog_course(conn, code) or db.offering_history(conn, code)
        if not known:
            raise ToolError(f"Unknown course {code!r}. Use boun_search_courses to find the right code.")
        raise ToolError(f"Prerequisite data for {code} has not been ingested yet (run bounmcp-ingest with --prereqs).")
    have = {normalize_code(t) for t in taken}
    conditions = PrereqCondition(**p["conditions"]) if p["conditions"] else None
    if not p["found"]:
        return PrereqReport(
            code=code, found=False, groups=[], alternatives=[], corequisites=[], conditions=None,
            satisfied=None, missing=[],
            note="The registration system has no prerequisites recorded for this course. "
                 "This does not mean the course does not exist; check the department catalog for advisory prerequisites.",
        )
    missing = missing_prereqs(p, have)
    satisfied = not missing
    notes = ["course prerequisites satisfied" if satisfied else "course prerequisites not satisfied"]
    note = "; ".join(notes + condition_notes(conditions))
    return PrereqReport(
        code=code, found=True, groups=p["groups"], alternatives=p["alternatives"],
        corequisites=p["corequisites"], conditions=conditions, satisfied=satisfied, missing=missing, note=note,
    )


@mcp.tool(title="Get course quota", annotations=READ_ONLY)
async def boun_get_course_quota(
    ctx: Context[AppState],
    code: Annotated[str, Field(description="Course code, e.g. 'CMPE150'")],
    section: Annotated[str, Field(description="Two-digit section, default '01'")] = "01",
    term: Annotated[str | None, Field(description="Term like '2026/2027-1'; defaults to the latest ingested term")] = None,
) -> QuotaReport:
    """Classroom capacity, departmental quotas, 'open only for' restrictions and whether instructor
    consent is required, from the most recent quota snapshot."""
    conn = get_conn(ctx)
    term = resolve_term(conn, term)
    code = normalize_code(code)
    section = section.strip().zfill(2)
    q = db.get_quota(conn, code, section, term)
    if q is None or not q["found"]:
        raise ToolError(
            f"No quota snapshot for {code}.{section} in {term}. Verify the section with "
            "boun_get_course_details; quotas are ingested with `bounmcp-ingest schedule --quotas`."
        )
    rows = [QuotaRow(**r) for r in q["rows"]]
    return QuotaReport(
        code=code, section=section, term=term, capacity=q["capacity"],
        open_only_for=q["open_only_for"], not_open_for=q["not_open_for"], rows=rows,
        consent_required=any(r.quota == "Consent Of Instructor" for r in rows),
        scraped_at=q["scraped_at"],
    )


@mcp.tool(title="Get course offering history", annotations=READ_ONLY)
async def boun_get_course_offering_history(
    ctx: Context[AppState],
    code: Annotated[str, Field(description="Course code, e.g. 'CMPE250'")],
) -> OfferingHistory:
    """Which terms a course was offered in, how many sections and which instructors, with a simple
    'fall only' / 'spring only' / 'every term' pattern over the ingested terms."""
    conn = get_conn(ctx)
    code = normalize_code(code)
    hist = db.offering_history(conn, code)
    if not hist:
        raise ToolError(f"No offerings of {code!r} in any ingested term. Use boun_search_courses to find the right code.")
    terms = db.term_list(conn)
    return OfferingHistory(
        code=code,
        terms=[TermOffering(**h) for h in hist],
        pattern=offering_pattern([h["term"] for h in hist], terms),
        terms_checked=terms,
    )


_RESEARCH = re.compile(r"\bTHESIS\b|GUIDED RESEARCH|DIRECTED (STUDY|STUDIES|READING)", re.IGNORECASE)


@mcp.tool(title="Get instructor info", annotations=READ_ONLY)
async def boun_get_instructor_info(
    ctx: Context[AppState],
    name: Annotated[str, Field(min_length=3, description="Name or surname, e.g. 'Tuna Tuğcu' (case and Turkish letters are ignored)")],
    include_research: Annotated[bool, Field(description="Also list thesis, guided research and directed study sections")] = False,
    term: Annotated[str | None, Field(description="Term that counts as 'now'; defaults to the latest ingested term")] = None,
) -> InstructorReport:
    """Courses an instructor teaches now and has taught in every ingested term. Teaching assistants are not
    in the registration data."""
    conn = get_conn(ctx)
    term = resolve_term(conn, term)
    rows = db.instructor_sections(conn, name)
    if not rows:
        raise ToolError(f"No instructor matches {name!r} in any ingested term. Try the surname only; assistants are not listed.")
    people: dict[str, dict[str, list[dict]]] = defaultdict(lambda: defaultdict(list))
    for r in rows:
        if include_research or not _RESEARCH.search(r["name"]):
            people[r["instructor"]][r["code"]].append(r)
        else:
            people[r["instructor"]]  # keep the person even when only research sections exist
    note = "Thesis and research sections are left out." if not include_research else ""
    if len(people) > 10:
        note += f" {len(people)} people match; the first 10 are shown, give a fuller name."
    return InstructorReport(
        term=term, terms_checked=db.term_list(conn), note=note.strip(),
        instructors=[
            InstructorInfo(instructor=person, courses=[
                TaughtCourse(
                    code=code, name=rs[-1]["name"], terms=list(dict.fromkeys(r["term"] for r in rs)),
                    sections_now=[f"{code}.{r['section']}" for r in rs if r["term"] == term],
                )
                for code, rs in sorted(courses.items())
            ])
            for person, courses in sorted(people.items())[:10]
        ],
    )


@mcp.tool(title="Get ECTS catalog", annotations=READ_ONLY)
async def boun_get_ects_catalog(
    ctx: Context[AppState],
    department: Annotated[str, Field(description="Course-code prefix, e.g. 'CMPE'")],
    min_ects: Annotated[float, Field(ge=0, description="Only courses with at least this many ECTS")] = 0,
    offered_only: Annotated[bool, Field(description="Only courses with a section in the term")] = False,
    term: Annotated[str | None, Field(description="Term like '2026/2027-1'; defaults to the latest ingested term")] = None,
    limit: Annotated[int, Field(ge=1, le=200, description="Maximum courses to return")] = 60,
) -> EctsCatalog:
    """Every catalog course of a prefix with credits, ECTS and weekly hours, including courses not
    offered now, highest ECTS first."""
    conn = get_conn(ctx)
    term = resolve_term(conn, term)
    prefix = department.strip().upper()
    offered = db.offered_codes(conn, term)
    rows = [r for r in db.ects_catalog(conn, prefix) if (r["ects"] or 0) >= min_ects]
    if offered_only:
        rows = [r for r in rows if r["code"] in offered]
    if not rows:
        raise ToolError(f"No catalog courses for {prefix!r} with these filters. Use boun_list_departments for the prefixes.")
    rows.sort(key=lambda r: (-(r["ects"] or 0), r["code"]))
    return EctsCatalog(
        term=term, department=prefix, total=len(rows),
        courses=[EctsCourse(**r, offered=r["code"] in offered) for r in rows[:limit]],
    )


@mcp.custom_route("/health", methods=["GET"])
async def health(request: Request) -> PlainTextResponse:
    return PlainTextResponse("ok")


# ------------------------------------------------------------------ entry points


def main(transport: Literal["stdio", "http"] = "stdio") -> None:
    logging.basicConfig(stream=sys.stderr, level=logging.INFO)
    if transport == "stdio":
        mcp.run(transport="stdio")
        return
    hosts = [h for h in os.environ.get("BOUNMCP_ALLOWED_HOSTS", "localhost,127.0.0.1").split(",") if h]
    mcp.run(
        transport="streamable-http",
        host="0.0.0.0",
        port=int(os.environ.get("PORT", "8000")),
        transport_security=TransportSecuritySettings(
            allowed_hosts=hosts + [f"{h}:*" for h in hosts], allowed_origins=[]
        ),
    )


if __name__ == "__main__":
    main("http" if sys.argv[1:2] == ["http"] else "stdio")
