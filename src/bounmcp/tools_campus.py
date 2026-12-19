"""Exam and classroom tools."""

from __future__ import annotations

import re
import sqlite3
from collections import Counter
from typing import Annotated

from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from bounmcp import db
from bounmcp.app import READ_ONLY, AppState, exam_time, get_conn, load_section, mcp, resolve_term, slot_time
from bounmcp.models import Day, normalize_code
from bounmcp.schedule import Sect, cell_key, final_clashes
from bounmcp.tools_models import (
    EmptyRooms,
    ExamCalendar,
    ExcuseExam,
    ExcuseExams,
    FinalExam,
    FinalExams,
    RoomSchedule,
    RoomSlot,
)


def _exam_out(conn: sqlite3.Connection, s: Sect, term: str) -> FinalExam | None:
    """Date and slot of the section (kept in step with the published schedule by the ingest), and the
    rooms the published schedule gives to its instructor, matched by surname."""
    if s.exam is None:
        return None
    folded = db.tr_fold(s.row["instructor"])
    lines = [e for e in db.exams(conn, term, "final", s.code) if db.tr_fold(e["instructor"]) in folded]
    rooms = sorted({e["room"] for e in lines if (e["date"], e["slot"]) == s.exam and e["room"]})
    return FinalExam(
        section=s.ref, name=s.row["name"], instructor=s.row["instructor"],
        date=s.exam[0], time=exam_time(conn, term, *s.exam), rooms=rooms,
    )


@mcp.tool(title="Get final exam", annotations=READ_ONLY)
async def boun_get_final_exam(
    ctx: Context[AppState],
    code: Annotated[str, Field(description="Course code, e.g. 'CMPE322'")],
    term: Annotated[str | None, Field(description="Term like '2026/2027-1'; defaults to the latest ingested term")] = None,
) -> FinalExams:
    """Final exam date, time and rooms of every section of a course."""
    conn = get_conn(ctx)
    term = resolve_term(conn, term)
    code = normalize_code(code)
    rows = db.get_sections(conn, code, term)
    if not rows:
        raise ToolError(f"No sections of {code!r} in term {term}. Use boun_search_courses to find the right code.")
    exams = {f"{code}.{r['section']}": _exam_out(conn, Sect.from_row(r), term) for r in rows}
    return FinalExams(
        code=code, term=term, exams=[e for e in exams.values() if e], without_exam=[ref for ref, e in exams.items() if not e]
    )


@mcp.tool(title="Get my exam calendar", annotations=READ_ONLY)
async def boun_get_my_exam_calendar(
    ctx: Context[AppState],
    sections: Annotated[list[str], Field(min_length=1, max_length=12, description="The student's sections, e.g. ['CMPE322.01', 'IE310.01']")],
    term: Annotated[str | None, Field(description="Term like '2026/2027-1'; defaults to the latest ingested term")] = None,
) -> ExamCalendar:
    """The student's final exams in date order with rooms, exams at the same time, and days with several exams."""
    conn = get_conn(ctx)
    term = resolve_term(conn, term)
    sects = [load_section(conn, r, term) for r in dict.fromkeys(sections)]
    found = [(s, e) for s in sects if (e := _exam_out(conn, s, term))]
    exams = sorted((e for _, e in found), key=lambda e: (e.date, e.time, e.section))
    per_day = Counter(e.date for e in exams)
    return ExamCalendar(
        term=term, exams=exams,
        clashes=[f"{a} / {b}: {w[0]} {exam_time(conn, term, *w)}" for a, b, w in final_clashes(s for s, _ in found)],
        busy_days=[f"{d}: {n} exams" for d, n in sorted(per_day.items()) if n > 1],
        without_exam=[s.ref for s in sects if s.ref not in {e.section for e in exams}],
    )


@mcp.tool(title="Get excuse exams", annotations=READ_ONLY)
async def boun_get_excuse_exams(
    ctx: Context[AppState],
    code: Annotated[str | None, Field(description="Course code, e.g. 'MATH101'; omit for the whole schedule")] = None,
    term: Annotated[str | None, Field(description="Term like '2026/2027-1'; defaults to the latest ingested term")] = None,
) -> ExcuseExams:
    """E and excuse (mazeret) exam schedule of a term: date, time, instructor and room."""
    conn = get_conn(ctx)
    term = resolve_term(conn, term)
    rows = db.exams(conn, term, "excuse", normalize_code(code) if code else None)
    note = "Excuse exams need an approved application to the registrar (OIDB)."
    if not rows:
        note = "No excuse exam is in the schedule stored for this term; it may not be announced yet. " + note
    return ExcuseExams(
        term=term, note=note,
        exams=[
            ExcuseExam(code=r["code"], date=r["date"], time=r["time"], instructor=r["instructor"], room=r["room"])
            for r in rows
        ],
    )


def _room_key(room: str) -> str:
    return re.sub(r"\s+", "", db.tr_fold(room))


@mcp.tool(title="Get room schedule", annotations=READ_ONLY)
async def boun_get_room_schedule(
    ctx: Context[AppState],
    room: Annotated[str, Field(description="Room as on the schedule page, e.g. 'BM A2' or 'NH 102' (spaces and case are ignored)")],
    term: Annotated[str | None, Field(description="Term like '2026/2027-1'; defaults to the latest ingested term")] = None,
) -> RoomSchedule:
    """Weekly classes in a room."""
    conn = get_conn(ctx)
    term = resolve_term(conn, term)
    meetings = db.room_meetings(conn, term)
    mine = [m for m in meetings if _room_key(m["room"]) == _room_key(room)]
    if not mine:
        building = _room_key(room)[:2]
        near = sorted({m["room"] for m in meetings if _room_key(m["room"]).startswith(building)})[:15]
        raise ToolError(f"No classes in room {room!r} in {term}. Rooms with a similar name: {', '.join(near) or 'none'}.")
    mine.sort(key=lambda m: (*cell_key((m["day"], m["slot"])), m["code"]))
    return RoomSchedule(
        term=term, room=mine[0]["room"],
        meetings=[
            RoomSlot(day=m["day"], time="-".join(slot_time(m["slot"])), section=f"{m['code']}.{m['section']}",
                     kind=m["kind"], name=m["name"], instructor=m["instructor"])
            for m in mine
        ],
    )


@mcp.tool(title="Find empty room", annotations=READ_ONLY)
async def boun_find_empty_room(
    ctx: Context[AppState],
    day: Annotated[Day, Field(description="M, T, W, Th, F, St or Su")],
    slot: Annotated[int, Field(ge=1, le=14, description="Start slot; slot n starts at (8+n):00, so 14:00 is slot 6")],
    hours: Annotated[int, Field(ge=1, le=6, description="How many consecutive hours the room must be free")] = 1,
    building: Annotated[str | None, Field(description="Building prefix of the room code, e.g. 'NH', 'BM', 'İB'")] = None,
    term: Annotated[str | None, Field(description="Term like '2026/2027-1'; defaults to the latest ingested term")] = None,
) -> EmptyRooms:
    """Classrooms without a class at a given day and time, based on the weekly course schedule."""
    conn = get_conn(ctx)
    term = resolve_term(conn, term)
    meetings = db.room_meetings(conn, term)
    last = min(slot + hours - 1, 14)
    # 'TBA ...' is a placeholder, not a room.
    rooms = {_room_key(m["room"]): m["room"] for m in meetings if not m["room"].startswith("TBA")}
    busy = {_room_key(m["room"]) for m in meetings if m["day"] == day and slot <= m["slot"] <= last}
    prefix = _room_key(building) if building else ""
    free = sorted(name for key, name in rooms.items() if key not in busy and key.startswith(prefix))
    return EmptyRooms(
        term=term, day=day, time=f"{slot_time(slot)[0]}-{slot_time(last)[1]}", rooms=free,
        note="Only the weekly course schedule is known: exams, events, reservations and locked rooms are not.",
    )
