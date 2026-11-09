"""BounMCP: MCP server exposing the ingested Boğaziçi course data as read-only tools."""

from __future__ import annotations

import logging
import os
import re
import sqlite3
import sys
from collections import defaultdict
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Annotated, Literal

from mcp.server import MCPServer
from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from pydantic import Field
from starlette.requests import Request
from starlette.responses import PlainTextResponse

from bounmcp import db
from bounmcp.models import CODE_NUMBER, CODE_PREFIX, PrereqCondition, QuotaRow, normalize_code
from bounmcp.tools_models import (
    CatalogInfo,
    Conflict,
    ConflictReport,
    CourseDetails,
    CourseHit,
    DepartmentItem,
    DepartmentList,
    FinalClash,
    MeetingOut,
    OfferingHistory,
    PrereqReport,
    QuotaReport,
    SearchResult,
    SectionDetail,
    TermOffering,
)

logger = logging.getLogger(__name__)

_SECTION_REF = re.compile(rf"^(?P<code>{CODE_PREFIX}{CODE_NUMBER})\.(?P<sec>\d{{1,2}})$")


@dataclass
class AppState:
    conn: sqlite3.Connection


@asynccontextmanager
async def app_lifespan(server: MCPServer) -> AsyncIterator[AppState]:
    conn = db.connect(os.environ.get("BOUNMCP_DB", "data/boun.sqlite"))
    try:
        yield AppState(conn=conn)
    finally:
        conn.close()


mcp = MCPServer(
    "bounmcp",
    instructions=(
        "Boğaziçi University course data: departments, sections with weekly meeting slots and rooms, "
        "final exam dates, quotas, prerequisites and offering history. Course codes are department "
        "prefix plus number with no space (CMPE250, EE212); sections are CODE.SEC (CMPE250.01). "
        "Lecture slot n runs (8+n):00-(8+n):50. Typical flow: boun_search_courses -> "
        "boun_get_course_details -> boun_check_schedule_conflicts / boun_check_prerequisites."
    ),
    lifespan=app_lifespan,
)

READ_ONLY = ToolAnnotations(read_only_hint=True, open_world_hint=False, idempotent_hint=True)


def _conn(ctx: Context[AppState]) -> sqlite3.Connection:
    return ctx.request_context.lifespan_context.conn


def _resolve_term(conn: sqlite3.Connection, term: str | None) -> str:
    if term:
        return term
    latest = db.latest_term(conn)
    if latest is None:
        raise ToolError("The database holds no terms yet. Run `bounmcp-ingest schedule --term ...` first.")
    return latest


def _slot_time(slot: int) -> tuple[str, str]:
    return f"{8 + slot:02d}:00", f"{8 + slot:02d}:50"


def _meeting_out(m: dict) -> MeetingOut:
    start, end = _slot_time(m["slot"])
    return MeetingOut(kind=m["kind"], day=m["day"], slot=m["slot"], start=start, end=end, room=m["room"])


def _section_detail(s: dict) -> SectionDetail:
    return SectionDetail(
        section=s["section"],
        instructor=s["instructor"],
        credits=s["credits"],
        ects=s["ects"],
        meetings=[_meeting_out(m) for m in s["meetings"]],
        exam_date=s["exam_date"],
        exam_slot=s["exam_slot"],
        required_for=s["required_for"],
        warnings=s["warnings"],
    )


def _unknown_course(code: str, term: str) -> ToolError:
    return ToolError(
        f"No sections of {code!r} in term {term}. Use boun_search_courses to find the right code, "
        "or pass another term."
    )


def _parse_section_ref(ref: str) -> tuple[str, str]:
    m = _SECTION_REF.match(normalize_code(ref))
    if m is None:
        raise ToolError(f"Section reference {ref!r} must look like 'CMPE250.01' (code, dot, section number).")
    return m.group("code"), m.group("sec").zfill(2)


# ------------------------------------------------------------------ tools


@mcp.tool(title="List departments", annotations=READ_ONLY)
async def boun_list_departments(
    ctx: Context[AppState],
    term: Annotated[str | None, Field(description="Term like '2026/2027-1'; defaults to the latest ingested term")] = None,
) -> DepartmentList:
    """List department short names (course-code prefixes such as CMPE) and full names that offer courses in a term."""
    conn = _conn(ctx)
    term = _resolve_term(conn, term)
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
    """Full-text search over offered sections (Turkish-insensitive). Returns one row per section;
    call boun_get_course_details for meeting times."""
    conn = _conn(ctx)
    term = _resolve_term(conn, term)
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
    conn = _conn(ctx)
    term = _resolve_term(conn, term)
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
    )


@mcp.tool(title="Check schedule conflicts", annotations=READ_ONLY)
async def boun_check_schedule_conflicts(
    ctx: Context[AppState],
    sections: Annotated[list[str], Field(min_length=2, max_length=12, description="Section references like ['CMPE250.01', 'MATH201.02']")],
    term: Annotated[str | None, Field(description="Term like '2026/2027-1'; defaults to the latest ingested term")] = None,
) -> ConflictReport:
    """Count weekly time-slot overlaps and final exam clashes between the given sections.
    Lectures and every LAB / PS group are included (a student attends one group, so a clash
    marked 'LAB 2' may be avoidable by choosing another group). Advisors normally allow at
    most 2 conflicting hours."""
    conn = _conn(ctx)
    term = _resolve_term(conn, term)
    refs = list(dict.fromkeys(_parse_section_ref(r) for r in sections))
    if len(refs) < 2:
        raise ToolError("Give at least two distinct section references, e.g. ['CMPE250.01', 'MATH201.02'].")
    cells: dict[tuple[str, int], list[tuple[str, str]]] = defaultdict(list)
    finals: dict[tuple[str, int], list[str]] = defaultdict(list)
    labels: list[str] = []
    for code, sec in refs:
        rows = [s for s in db.get_sections(conn, code, term) if s["section"] == sec]
        if not rows:
            raise ToolError(
                f"Section {code}.{sec} not found in term {term}. Check the code with boun_search_courses "
                "and the section number with boun_get_course_details."
            )
        s = rows[0]
        label = f"{code}.{sec}"
        labels.append(label)
        seen_cells: set[tuple[str, int]] = set()
        for m in s["meetings"]:
            cell = (m["day"], m["slot"])
            if cell in seen_cells:
                continue
            seen_cells.add(cell)
            kind = m["kind"] if m["kind"] == "LEC" else f"{m['kind']} {m['idx']}"
            cells[cell].append((label, kind))
        if s["exam_date"] and s["exam_slot"]:
            finals[(s["exam_date"], s["exam_slot"])].append(label)

    conflicts = [
        Conflict(a=a, b=b, day=day, slot=slot, kind_a=ka, kind_b=kb)
        for (day, slot), who in sorted(cells.items(), key=lambda kv: (kv[0][0], kv[0][1]))
        if len(who) > 1
        for i, (a, ka) in enumerate(who)
        for (b, kb) in who[i + 1 :]
    ]
    clashes = [
        FinalClash(a=a, b=b, date=date, slot=slot)
        for (date, slot), who in sorted(finals.items())
        if len(who) > 1
        for i, a in enumerate(who)
        for b in who[i + 1 :]
    ]
    conflict_hours = sum(1 for who in cells.values() if len(who) > 1)
    return ConflictReport(
        term=term,
        sections=labels,
        conflict_hours=conflict_hours,
        conflicts=conflicts,
        final_clashes=clashes,
        ok=conflict_hours <= 2,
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
    conn = _conn(ctx)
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
    missing: list[str] = []
    for row in p["groups"] + p["alternatives"]:
        if not any(c in have for c in row):
            missing.append(row[0])          # name the first option of each unmet row
    satisfied = not missing
    notes = ["course prerequisites satisfied" if satisfied else "course prerequisites not satisfied"]
    if conditions:
        if conditions.gpa_limit:
            notes.append(f"GPA must be at least {conditions.gpa_limit}")
        if conditions.senior:
            notes.append("senior standing required")
        if conditions.junior:
            notes.append("junior standing required")
        if conditions.consent_and or conditions.consent_or:
            notes.append("instructor consent involved")
    note = "; ".join(notes)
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
    conn = _conn(ctx)
    term = _resolve_term(conn, term)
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


def _pattern(terms: list[str]) -> str:
    if not terms:
        return "unknown"
    seasons = {int(t.split("-")[1]) for t in terms}
    regular = seasons - {3}
    if regular == {1, 2}:
        return "every term"
    if regular == {1}:
        return "fall only"
    if regular == {2}:
        return "spring only"
    return "irregular"


@mcp.tool(title="Get course offering history", annotations=READ_ONLY)
async def boun_get_course_offering_history(
    ctx: Context[AppState],
    code: Annotated[str, Field(description="Course code, e.g. 'CMPE250'")],
) -> OfferingHistory:
    """Which terms a course was offered in, how many sections and which instructors, with a simple
    'fall only' / 'spring only' / 'every term' pattern over the ingested terms."""
    conn = _conn(ctx)
    code = normalize_code(code)
    hist = db.offering_history(conn, code)
    if not hist:
        raise ToolError(f"No offerings of {code!r} in any ingested term. Use boun_search_courses to find the right code.")
    return OfferingHistory(
        code=code,
        terms=[TermOffering(**h) for h in hist],
        pattern=_pattern([h["term"] for h in hist]),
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
