"""Planning tools: curricula, remaining courses, elective pools and semester plans."""

from __future__ import annotations

import sqlite3
from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Annotated, Literal

from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from bounmcp import db
from bounmcp.app import (
    READ_ONLY,
    AppState,
    condition_notes,
    curriculum,
    department_names,
    exam_time,
    facts_of,
    get_conn,
    load_section,
    load_sections,
    mcp,
    missing_prereqs,
    resolve_term,
    shorten,
    slot_time,
    times,
    with_eligibility,
)
from bounmcp.curriculum import Curriculum, Slot, load_curricula, place_courses, pool_accepts
from bounmcp.models import COURSE_CODE, Day, PrereqCondition, normalize_code
from bounmcp.schedule import (
    MAX_CONFLICT_HOURS,
    Sect,
    best_timetable,
    final_clashes,
    find_combinations,
    fitting_groups,
    offering_pattern,
    timetable_cost,
)
from bounmcp.tools_models import (
    AlternativeSection,
    AlternativeSections,
    CourseOption,
    CurriculumReport,
    CurriculumSemester,
    CurriculumSlot,
    ElectiveCourse,
    ElectiveOptions,
    ElectiveSection,
    ExcludedCourse,
    FilledSlot,
    PlannedSection,
    PoolAlternatives,
    PoolInfo,
    RemainingCourse,
    RemainingCourses,
    RemainingElective,
    SemesterPlan,
    SemesterPlans,
)


@mcp.tool(title="Get curriculum", annotations=READ_ONLY)
async def boun_get_curriculum(
    ctx: Context[AppState],
    department: Annotated[str, Field(description="Department code; only 'CMPE' is stored so far")] = "CMPE",
    version: Annotated[str, Field(description="'2025' for the current curriculum, 'pre-2025' for the previous one")] = "2025",
) -> CurriculumReport:
    """A department's undergraduate curriculum by semester: fixed courses, elective slots, official
    course replacements and the rule of each elective pool (HSS, departmental, complementary, science)."""
    cur = curriculum(department, version)
    wanted = Counter(s.pool for _, s in cur.slots() if s.code is None and s.pool)
    return CurriculumReport(
        department=cur.department, version=cur.version, title=cur.title,
        source_url=cur.source_url, retrieved=cur.retrieved,
        semesters=[
            CurriculumSemester(number=sem.number, slots=[CurriculumSlot(**s.model_dump()) for s in sem.slots])
            for sem in cur.semesters
        ],
        pools=[
            PoolInfo(pool=name, title=p.title, slots=wanted[name], note=p.note, source_url=p.source_url)
            for name, p in cur.pools.items()
        ],
        notes=cur.notes,
    )


def _course_option(
    conn: sqlite3.Connection, cur: Curriculum, slot: Slot, code: str, have: set[str], offered: set[str], terms: list[str]
) -> CourseOption:
    """Prerequisite state of one way to fill a fixed slot: registration rules if recorded,
    else the prerequisites printed in the curriculum."""
    replaced = {s.code: s.accepts for _, s in cur.slots() if s.code}
    listed = [c for c in slot.prerequisites if c != "SENIOR"] if code == slot.code else []
    missing = [c for c in listed if not have & {c, *replaced.get(c, [])}]
    met = not missing if listed else None
    notes = ["senior standing required"] if "SENIOR" in slot.prerequisites else []
    p = db.get_prerequisites(conn, code)
    if p and p["found"]:
        curriculum_met, missing = met, missing_prereqs(p, have)
        met = not missing
        notes += condition_notes(PrereqCondition(**p["conditions"]) if p["conditions"] else None)
        if curriculum_met and not met:
            notes.append(
                f"sources disagree: the curriculum asks for {' and '.join(listed)}, which is passed, but the "
                "registration system does not accept it; ask the advisor about consent"
            )
    return CourseOption(
        code=code, offered=code in offered,
        usually_offered=offering_pattern([h["term"] for h in db.offering_history(conn, code)], terms),
        prerequisites_met=met, missing=missing,
        conditions="; ".join(notes) or None,
    )


@mcp.tool(title="Get remaining courses", annotations=READ_ONLY)
async def boun_get_remaining_courses(
    ctx: Context[AppState],
    taken: Annotated[list[str], Field(description="Courses the student has passed, e.g. ['MATH101', 'CMPE150', 'HIST105']")],
    version: Annotated[
        Literal["2025", "pre-2025"],
        Field(description="Curriculum the student follows; ask if unknown. 'pre-2025' is the one before Curriculum 2025"),
    ],
    department: Annotated[str, Field(description="Department code; only 'CMPE' is stored so far")] = "CMPE",
    term: Annotated[str | None, Field(description="Term like '2026/2027-1'; defaults to the latest ingested term")] = None,
) -> RemainingCourses:
    """Which curriculum courses and elective slots a student still needs to graduate, given the courses
    passed. Says for each required course whether it is offered in the term and whether its
    prerequisites are met. Use boun_get_elective_options with a returned `pool` to find courses for a slot."""
    conn = get_conn(ctx)
    cur = curriculum(department, version)
    term = resolve_term(conn, term)
    codes = [normalize_code(c) for c in taken]
    have = set(codes)
    hss = db.hss_courses(conn)
    offered, terms = db.offered_codes(conn, term), db.term_list(conn)
    placed = place_courses(cur, codes, hss, facts_of(conn))

    required: list[RemainingCourse] = []
    elective_semesters: dict[str, list[int]] = defaultdict(list)
    completed: list[FilledSlot] = []
    slots = cur.slots()
    for i, (semester, slot) in enumerate(slots):
        if i in placed.filled:
            completed.append(FilledSlot(semester=semester, slot=slot.code or slot.pool, course=placed.filled[i]))
        elif slot.code is None:
            elective_semesters[slot.pool].append(semester)
        else:
            options = [_course_option(conn, cur, slot, c, have, offered, terms) for c in (slot.code, *slot.accepts)]
            required.append(
                RemainingCourse(
                    semester=semester, code=slot.code, title=slot.title, credits=slot.credits, ects=slot.ects,
                    options=options, can_take_now=any(o.offered and not o.missing for o in options), note=slot.note,
                )
            )
    notes = ["Grades, GPA and standing are not checked; the advisor and the registration system decide."]
    if not hss:
        notes.append("The HSS list is not ingested, so no passed course was counted as an HSS elective.")
    if placed.unplaced:
        notes.append("Courses in not_counted fill no slot: not eligible, or every matching slot is already full.")
    return RemainingCourses(
        department=cur.department, version=cur.version, term=term,
        slots_total=len(slots), slots_filled=len(completed), required=required,
        electives=[
            RemainingElective(pool=p, title=cur.pools[p].title, count=len(sems), semesters=sems, note=cur.pools[p].note)
            for p, sems in elective_semesters.items()
        ],
        completed=completed, not_counted=placed.unplaced, note=" ".join(notes),
    )


@dataclass
class Student:
    """The student side of a planning question."""

    names: set[str] | None  # program names of the department, for quota checks
    taken: set[str] | None  # None: prerequisites are not checked
    version: str
    department: str | None

    def curriculum(self) -> Curriculum | None:
        key = ((self.department or "").strip().upper(), self.version)
        return load_curricula().get(key)


def _student(
    conn: sqlite3.Connection, department: str | None, version: str, taken: list[str] | None
) -> Student:
    return Student(
        names=department_names(conn, department) if department else None,
        taken={normalize_code(c) for c in taken} if taken is not None else None,
        version=version, department=department,
    )


def _prereq_state(conn: sqlite3.Connection, code: str, taken: set[str] | None) -> tuple[bool | None, list[str], list[str]]:
    """(met, missing courses, notes) from the registration rules; met is None when nothing can be said."""
    p = db.get_prerequisites(conn, code)
    if not p or not p["found"]:
        return None, [], []
    notes = [f"requires {' or '.join(row)}" for row in p["groups"] + p["alternatives"]]
    notes += condition_notes(PrereqCondition(**p["conditions"]) if p["conditions"] else None)
    if taken is None:
        return None, [], notes
    missing = missing_prereqs(p, taken)
    return not missing, missing, notes


@dataclass
class Candidate:
    code: str
    sections: list[Sect]
    prerequisites_met: bool | None
    notes: list[str]
    description: str | None


@dataclass
class PoolSearch:
    title: str
    rule: str
    candidates: list[Candidate] = field(default_factory=list)
    no_quota: int = 0
    unmet: int = 0
    hss_source: dict = field(default_factory=dict)


def _pool_candidates(
    conn: sqlite3.Connection, pool: str, student: Student, term: str, skip: set[str], query: str | None = None
) -> PoolSearch:
    """Courses offered in the term that count for a pool and that the student may register for."""
    hss = db.hss_courses(conn)
    cur = student.curriculum()
    if cur is None and pool != "HSS":
        if not student.department:
            raise ToolError(f"Pool {pool!r} belongs to a department curriculum; pass department, e.g. 'CMPE'.")
        cur = curriculum(student.department, student.version)  # raises with the stored curricula
    if cur and pool not in cur.pools:
        raise ToolError(f"{cur.department} {cur.version} has no pool {pool!r}. Pools: {', '.join(cur.pools)}.")
    uses_hss = pool == "HSS" or "HSS" in cur.pools[pool].any_of
    if uses_hss and not hss:
        raise ToolError("The HSS list has not been ingested yet. Run `bounmcp-ingest hss --pdf <file>` first.")
    found = PoolSearch(
        title=cur.pools[pool].title if cur else "Humanities and Social Sciences Elective",
        rule=cur.pools[pool].note if cur else "From the HSS list the university announces each semester.",
        hss_source=next(iter(hss.values())) if uses_hss else {},
    )
    limited = cur.limited_codes(pool) if cur else set()
    if limited & (skip | (student.taken or set())):
        skip = skip | limited  # only one of them counts, and the student has it
    # Required courses cannot count as electives.
    skip = skip | (student.taken or set()) | (cur.required_codes() if cur else set())
    words = db.tr_fold(query or "").split()
    facts = facts_of(conn)
    for code in sorted(db.offered_codes(conn, term) - skip):
        if not (pool_accepts(cur, pool, code, hss, facts) if cur else code in hss):
            continue
        listed = hss.get(code, {}) if uses_hss else {}
        rows = db.get_sections(conn, code, term)
        if words:
            turkish = (db.get_catalog_course(conn, code) or {}).get("name_tr")
            text = [code, rows[0]["name"], turkish, listed.get("name"), listed.get("description")]
            folded = db.tr_fold(" ".join(t for t in text if t))
            if not all(w in folded for w in words):
                continue
        met, _, notes = _prereq_state(conn, code, student.taken)
        if met is False:
            found.unmet += 1
            continue
        if not notes and listed.get("prereq_note"):
            notes = [f"HSS list says: {listed['prereq_note']}"]
        sections = [with_eligibility(conn, r, term, student.names) for r in rows]
        sections = [s for s in sections if s.eligibility != "no quota"]
        if not sections:
            found.no_quota += 1
            continue
        found.candidates.append(Candidate(code, sections, met, notes, listed.get("description")))
    return found


def _exam_text(conn: sqlite3.Connection, term: str, exam: tuple[str, int] | None) -> str | None:
    return f"{exam[0]} {exam_time(conn, term, *exam)}" if exam else None


@mcp.tool(title="Get elective options", annotations=READ_ONLY)
async def boun_get_elective_options(
    ctx: Context[AppState],
    pool: Annotated[
        str,
        Field(description="'HSS' (humanities and social sciences, for every department), or a pool of the department's "
                          "curriculum: 'CMPE' departmental, 'CC' complementary, 'XSCI' science, 'XSPX' specified"),
    ] = "HSS",
    query: Annotated[
        str | None,
        Field(description="Words to find in the code, the English or Turkish name or the description, e.g. 'film', 'PHIL'"),
    ] = None,
    taken: Annotated[
        list[str] | None,
        Field(description="Courses already passed: they are left out, and so are courses whose prerequisites are not met"),
    ] = None,
    current_sections: Annotated[
        list[str] | None,
        Field(max_length=12, description="Sections already in the schedule, e.g. ['CMPE250.01']; only sections that add no "
                                         "conflict hour and no final exam clash are returned"),
    ] = None,
    department: Annotated[
        str | None,
        Field(description="Student's department code, e.g. 'CMPE'. Strongly recommended: hides courses whose quotas are "
                          "only for other departments. Needed for pools other than HSS"),
    ] = None,
    version: Annotated[Literal["2025", "pre-2025"], Field(description="Curriculum version of the department")] = "2025",
    term: Annotated[str | None, Field(description="Term like '2026/2027-1'; defaults to the latest ingested term")] = None,
    limit: Annotated[int, Field(ge=1, le=50, description="Maximum courses to return")] = 15,
) -> ElectiveOptions:
    """Courses offered this term that count for an elective pool, with sections and times, optionally only
    those that fit the student's current schedule, prerequisites and department quotas. Most students
    need two HSS electives to graduate; use this tool with pool='HSS' to find them."""
    conn = get_conn(ctx)
    term = resolve_term(conn, term)
    pool = pool.strip().upper()
    student = _student(conn, department, version, taken)
    current = load_sections(conn, current_sections, term)
    exams = {s.exam for s in current if s.exam}
    found = _pool_candidates(conn, pool, student, term, {s.code for s in current}, query)

    courses: list[ElectiveCourse] = []
    others: list[str] = []
    hidden_conflict = 0
    for c in found.candidates:
        fitting = [
            (s, groups) for s in c.sections
            if s.exam not in exams and (groups := fitting_groups(s, current)) is not None
        ]
        row = c.sections[0].row
        if not fitting:
            hidden_conflict += 1
        elif len(courses) == limit:
            others.append(f"{c.code} {row['name']}")
        else:
            courses.append(
                ElectiveCourse(
                    code=c.code, name=row["name"], credits=row["credits"], ects=row["ects"],
                    description=shorten(c.description), prerequisites_met=c.prerequisites_met,
                    prerequisite_note="; ".join(c.notes) or None,
                    sections=[
                        ElectiveSection(
                            section=s.row["section"], instructor=s.row["instructor"], times=times(s.row["meetings"]),
                            exam_date=s.row["exam_date"], exam_slot=s.row["exam_slot"],
                            registration=s.eligibility, groups=groups,
                        )
                        for s, groups in fitting
                    ],
                )
            )
    return ElectiveOptions(
        term=term, pool=pool, title=found.title, rule=found.rule,
        list_source=found.hss_source.get("source"), list_date=found.hss_source.get("list_date"),
        total=len(courses) + len(others), hidden_no_quota=found.no_quota,
        hidden_unmet_prerequisites=found.unmet, hidden_conflicts=hidden_conflict, courses=courses, others=others,
    )


_PREFERENCE = {"open": 0, "unknown": 1, "consent": 2}


def _fill_pools(
    pools: list[tuple[str, list[Sect]]], plan: list[Sect], limited: dict[str, set[str]]
) -> tuple[list[Sect], list[tuple[str, Sect | None, list[Sect]]]]:
    """Add one section per requested pool slot that brings no new conflict and no final clash.

    `limited` has, per pool, the courses of which a plan may hold only one."""
    plan = list(plan)
    picks = []
    for pool, candidates in pools:
        cost = timetable_cost(plan)
        codes, exams = {s.code for s in plan}, {s.exam for s in plan if s.exam}
        fits: list[Sect] = []
        for s in candidates:
            if s.code in codes or s.exam in exams or any(f.code == s.code for f in fits):
                continue
            if s.code in limited[pool] and codes & limited[pool]:
                continue
            if timetable_cost([*plan, s]) == cost:
                fits.append(s)
                if len(fits) == 8:
                    break
        picks.append((pool, fits[0] if fits else None, fits[1:]))
        plan += fits[:1]
    return plan, picks


def _plan_out(
    conn: sqlite3.Connection, term: str, plan: Sequence[Sect], picks: list[tuple[str, Sect | None, list[Sect]]], requested: Sequence[str]
) -> SemesterPlan:
    table = best_timetable(plan)
    parallel = {label for s in plan for choice in s.choices for label in choice}
    dropped_groups = parallel - set(table.groups)
    pool_of = {s.ref: pool for pool, s, _ in picks if s}
    codes = {s.code for s in plan}
    return SemesterPlan(
        sections=[
            PlannedSection(
                section=s.ref, name=s.row["name"], instructor=s.row["instructor"],
                credits=s.row["credits"], ects=s.row["ects"],
                times=times([m for m in s.row["meetings"] if f"{s.ref} {m['kind']} {m['idx']}" not in dropped_groups]),
                exam=_exam_text(conn, term, s.exam), registration=s.eligibility, pool=pool_of.get(s.ref),
            )
            for s in plan
        ],
        electives=[
            PoolAlternatives(pool=p, picked=s.ref if s else None, also_fit=[f"{a.ref} {a.row['name']}" for a in rest])
            for p, s, rest in picks
        ],
        credits=sum(s.row["credits"] or 0 for s in plan), ects=sum(s.row["ects"] or 0 for s in plan),
        conflict_hours=table.conflict_hours,
        conflicts=[f"{d} slot {n} ({slot_time(n)[0]}): {' / '.join(who)}" for (d, n), who in table.conflicts.items()],
        groups=table.groups,
        final_clashes=[f"{a} / {b}: {_exam_text(conn, term, e)}" for a, b, e in final_clashes(plan)],
        left_out=[c for c in requested if c not in codes],
    )


@mcp.tool(title="Plan semester", annotations=READ_ONLY)
async def boun_plan_semester(
    ctx: Context[AppState],
    courses: Annotated[
        list[str],
        Field(min_length=1, max_length=10, description="What the student wants to take: course codes and elective pools, e.g. "
                                                       "['CMPE322', 'MATH202', 'HSS', 'CC']. Repeat a pool for two courses of it"),
    ],
    department: Annotated[str | None, Field(description="Student's department code, e.g. 'CMPE'; used for quotas and pools")] = None,
    taken: Annotated[
        list[str] | None, Field(description="Courses passed; when given, courses with unmet prerequisites are excluded")
    ] = None,
    keep_sections: Annotated[
        list[str] | None, Field(max_length=10, description="Sections that must stay in the plan, e.g. ['CMPE443.01']")
    ] = None,
    free_days: Annotated[list[Day] | None, Field(description="Days without any class, e.g. ['F']")] = None,
    max_conflicts: Annotated[
        int, Field(ge=0, le=MAX_CONFLICT_HOURS, description="Conflict hours to accept; advisors do not approve more than 2")
    ] = MAX_CONFLICT_HOURS,
    version: Annotated[Literal["2025", "pre-2025"], Field(description="Curriculum version, for the elective pools")] = "2025",
    term: Annotated[str | None, Field(description="Term like '2026/2027-1'; defaults to the latest ingested term")] = None,
    limit: Annotated[int, Field(ge=1, le=5, description="Number of plans to return")] = 3,
) -> SemesterPlans:
    """Build timetables for a term: picks sections and LAB/PS groups for the wanted courses, checks
    prerequisites and department quotas, and fills elective pools with courses that fit. Plans are ranked by
    number of courses, final exam clashes, conflict hours and consent needed."""
    conn = get_conn(ctx)
    term = resolve_term(conn, term)
    student = _student(conn, department, version, taken)
    wanted = [normalize_code(c) for c in courses]
    codes = list(dict.fromkeys(c for c in wanted if COURSE_CODE.match(c)))
    pool_names = [c for c in wanted if not COURSE_CODE.match(c)]
    days = free_days or []
    keep = load_sections(conn, keep_sections, term, student.names)
    stuck = [s.ref for s in keep if s.without_days(days) is None]
    keep = [s.without_days(days) or s for s in keep]
    kept = {s.code for s in keep}
    terms = db.term_list(conn)

    options: dict[str, list[Sect]] = {}
    excluded: list[ExcludedCourse] = []
    for code in codes:
        if code in kept:
            continue
        rows = db.get_sections(conn, code, term)
        sections = [with_eligibility(conn, r, term, student.names) for r in rows]
        allowed = [s for s in sections if s.eligibility != "no quota"]
        free = [f for s in allowed if (f := s.without_days(days))]
        met, missing, _ = _prereq_state(conn, code, student.taken)
        reason = None
        if not rows:
            pattern = offering_pattern([h["term"] for h in db.offering_history(conn, code)], terms)
            reason = f"not offered in {term} (usual pattern: {pattern})"
        elif met is False:
            reason = f"missing prerequisites: {', '.join(missing)}"
        elif not allowed:
            reason = f"no section has a quota for {department}"
        elif not free:
            reason = f"every section meets on {' or '.join(days)}"
        if reason:
            excluded.append(ExcludedCourse(course=code, reason=reason))
        else:
            options[code] = free

    pools: list[tuple[str, list[Sect]]] = []
    for name in pool_names:
        done = next((c for p, c in pools if p == name), None)
        if done is None:
            search = _pool_candidates(conn, name, student, term, kept | set(codes))
            done = [f for c in search.candidates for s in c.sections if (f := s.without_days(days))]
            done.sort(key=lambda s: (_PREFERENCE[s.eligibility], s.ref))
        pools.append((name, done))

    combos, complete = find_combinations(options, keep, max_conflicts, limit)
    cur = student.curriculum()
    limited = {name: cur.limited_codes(name) if cur else set() for name, _ in pools}
    plans = [_plan_out(conn, term, *_fill_pools(pools, c.sections, limited), list(options)) for c in combos]
    plans = [p for p in plans if p.sections]
    notes = ["Seat counts are not checked: quotas come from a snapshot and fill up during registration."]
    if taken is None:
        notes.append("Prerequisites were not checked because `taken` was not given.")
    if not department:
        notes.append("Department quotas were not checked because `department` was not given.")
    if stuck:
        notes.append(f"{', '.join(stuck)} cannot avoid {' or '.join(days)}, so that day is not free.")
    if not combos:
        notes.append("keep_sections alone exceed max_conflicts.")
    return SemesterPlans(term=term, plans=plans, excluded=excluded, search_complete=complete, note=" ".join(notes))


@mcp.tool(title="Find alternative sections", annotations=READ_ONLY)
async def boun_find_alternative_sections(
    ctx: Context[AppState],
    section: Annotated[str, Field(description="Section that is full or clashes, e.g. 'CMPE150.02'")],
    current_sections: Annotated[
        list[str] | None, Field(max_length=12, description="The rest of the schedule, e.g. ['MATH101.01']")
    ] = None,
    department: Annotated[str | None, Field(description="Student's department code, for quota checks")] = None,
    term: Annotated[str | None, Field(description="Term like '2026/2027-1'; defaults to the latest ingested term")] = None,
) -> AlternativeSections:
    """Other sections of the same course, with the conflict hours and final exam clashes each would add to
    the current schedule and whether the department may register. Best first."""
    conn = get_conn(ctx)
    term = resolve_term(conn, term)
    names = department_names(conn, department) if department else None
    target = load_section(conn, section, term)
    current = [s for s in load_sections(conn, current_sections, term) if s.code != target.code]
    base = best_timetable(current).conflict_hours
    out = []
    for row in db.get_sections(conn, target.code, term):
        s = with_eligibility(conn, row, term, names)
        if s.ref == target.ref:
            continue
        out.append(
            AlternativeSection(
                section=s.ref, instructor=row["instructor"], times=times(row["meetings"]),
                added_conflict_hours=best_timetable([*current, s]).conflict_hours - base,
                final_clash_with=[c.ref for c in current if s.exam and c.exam == s.exam],
                registration=s.eligibility,
            )
        )
    out.sort(key=lambda a: (a.registration == "no quota", a.added_conflict_hours, len(a.final_clash_with), a.section))
    return AlternativeSections(term=term, section=target.ref, alternatives=out)
