"""The MCP server object and the helpers shared by the tool modules."""

from __future__ import annotations

import os
import re
import sqlite3
import textwrap
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass

from mcp.server import MCPServer
from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from bounmcp import db
from bounmcp.curriculum import CourseFacts, Curriculum, load_curricula
from bounmcp.models import CODE_NUMBER, CODE_PREFIX, PrereqCondition, normalize_code
from bounmcp.schedule import Sect, eligibility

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
        "final exam dates, quotas, prerequisites, offering history, department curricula and elective pools "
        "(almost every student needs two HSS electives to graduate). Course codes are department "
        "prefix plus number with no space (CMPE250, EE212); sections are CODE.SEC (CMPE250.01). "
        "Lecture slot n runs (8+n):00-(8+n):50. Typical flow: boun_search_courses -> "
        "boun_get_course_details -> boun_check_schedule_conflicts / boun_check_prerequisites. "
        "For graduation questions: boun_get_remaining_courses -> boun_get_elective_options. To build a "
        "timetable: boun_plan_semester, which takes course codes and elective pools."
    ),
    lifespan=app_lifespan,
)

READ_ONLY = ToolAnnotations(read_only_hint=True, open_world_hint=False, idempotent_hint=True)


def get_conn(ctx: Context[AppState]) -> sqlite3.Connection:
    return ctx.request_context.lifespan_context.conn


def resolve_term(conn: sqlite3.Connection, term: str | None) -> str:
    if term:
        return term
    latest = db.latest_term(conn)
    if latest is None:
        raise ToolError("The database holds no terms yet. Run `bounmcp-ingest schedule --term ...` first.")
    return latest


def slot_time(slot: int) -> tuple[str, str]:
    return f"{8 + slot:02d}:00", f"{8 + slot:02d}:50"


def parse_section_ref(ref: str) -> tuple[str, str]:
    m = _SECTION_REF.match(normalize_code(ref))
    if m is None:
        raise ToolError(f"Section reference {ref!r} must look like 'CMPE250.01' (code, dot, section number).")
    return m.group("code"), m.group("sec").zfill(2)


def missing_prereqs(p: dict, have: set[str]) -> list[str]:
    """The first option of every prerequisite row that no passed course satisfies."""
    return [row[0] for row in p["groups"] + p["alternatives"] if not any(c in have for c in row)]


def condition_notes(conditions: PrereqCondition | None) -> list[str]:
    if conditions is None:
        return []
    notes = []
    if conditions.gpa_limit:
        notes.append(f"GPA must be at least {conditions.gpa_limit}")
    if conditions.senior:
        notes.append("senior standing required")
    if conditions.junior:
        notes.append("junior standing required")
    if conditions.consent_and or conditions.consent_or:
        notes.append("instructor consent involved")
    return notes


def facts_of(conn: sqlite3.Connection) -> Callable[[str], CourseFacts]:
    return lambda code: CourseFacts(**db.course_facts(conn, code))


def curriculum(department: str, version: str) -> Curriculum:
    curricula = load_curricula()
    cur = curricula.get((department.strip().upper(), version.strip().lower()))
    if cur is None:
        known = ", ".join(f"{d} {v}" for d, v in sorted(curricula))
        raise ToolError(
            f"No curriculum stored for {department!r} version {version!r}. Available: {known}. "
            "For other departments use the curriculum page of the department web site."
        )
    return cur


def department_names(conn: sqlite3.Connection, department: str) -> set[str]:
    names = db.department_names(conn, department.strip().upper())
    if not names:
        raise ToolError(f"Unknown department {department!r}. Use boun_list_departments for the codes.")
    return names


def load_section(conn: sqlite3.Connection, ref: str, term: str, names: set[str] | None = None) -> Sect:
    code, sec = parse_section_ref(ref)
    row = next((s for s in db.get_sections(conn, code, term) if s["section"] == sec), None)
    if row is None:
        raise ToolError(
            f"Section {code}.{sec} not found in term {term}. Check the code with boun_search_courses "
            "and the section number with boun_get_course_details."
        )
    return with_eligibility(conn, row, term, names)


def load_sections(conn: sqlite3.Connection, refs: list[str] | None, term: str, names: set[str] | None = None) -> list[Sect]:
    """The sections in the given order; two spellings of one section ('CMPE250.1', 'cmpe250.01') count once."""
    return [load_section(conn, f"{code}.{sec}", term, names) for code, sec in dict.fromkeys(map(parse_section_ref, refs or []))]


def with_eligibility(conn: sqlite3.Connection, row: dict, term: str, names: set[str] | None) -> Sect:
    status = eligibility(db.get_quota(conn, row["code"], row["section"], term), names) if names else "unknown"
    return Sect.from_row(row, status)


def exam_time(conn: sqlite3.Connection, term: str, date: str, slot: int) -> str:
    """Hours of a final exam slot. They depend on the day (on Fridays slot 3 starts at 18:00), so the
    published schedule decides; the usual three-hour blocks from 09:00 are only the fallback."""
    return db.final_slot_time(conn, term, date, slot) or f"{6 + 3 * slot:02d}:00-{9 + 3 * slot:02d}:00"


def times(meetings: list[dict]) -> list[str]:
    """Consecutive slots merged into readable ranges: 'T 13:00-14:50 NH 204', 'LAB 2 F 10:00-10:50'."""
    runs: list[dict] = []
    for m in meetings:
        prev = runs[-1] if runs else None
        if prev and all(prev[k] == m[k] for k in ("kind", "idx", "day", "room")) and m["slot"] == prev["last"] + 1:
            prev["last"] = m["slot"]
        else:
            runs.append({**m, "last": m["slot"]})
    return [
        f"{'' if r['kind'] == 'LEC' else f'{r["kind"]} {r["idx"]} '}{r['day']} "
        f"{slot_time(r['slot'])[0]}-{slot_time(r['last'])[1]} {r['room']}".strip()
        for r in runs
    ]


def shorten(text: str | None, width: int = 240) -> str | None:
    return textwrap.shorten(text, width, placeholder=" ...") if text else None
