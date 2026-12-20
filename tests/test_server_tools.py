import re
from datetime import date
from pathlib import Path

import pytest
from mcp import Client

from bounmcp import server
from bounmcp.db import (
    connect,
    has_surname,
    insert_quota,
    replace_exams,
    replace_hss_list,
    replace_prerequisites,
    replace_sections,
    sync_exam_dates,
    upsert_catalog,
    upsert_departments,
)
from bounmcp.ingest.parse_departments import parse_departments
from bounmcp.ingest.parse_prereq import parse_prerequisites
from bounmcp.ingest.parse_quota import parse_quota
from bounmcp.ingest.parse_schedule import parse_schedule
from bounmcp.models import (
    CatalogCourse,
    Department,
    ExamRow,
    HssCourse,
    HssList,
    Meeting,
    Prerequisites,
    Quota,
    QuotaRow,
    Section,
)

from .conftest import fixture_text

TERM = "2026/2027-1"
EXPECTED_TOOLS = {
    "boun_list_departments",
    "boun_search_courses",
    "boun_get_course_details",
    "boun_check_schedule_conflicts",
    "boun_check_prerequisites",
    "boun_get_course_quota",
    "boun_get_course_offering_history",
    "boun_get_curriculum",
    "boun_get_remaining_courses",
    "boun_get_elective_options",
    "boun_plan_semester",
    "boun_find_alternative_sections",
    "boun_get_final_exam",
    "boun_get_my_exam_calendar",
    "boun_get_excuse_exams",
    "boun_get_room_schedule",
    "boun_find_empty_room",
    "boun_get_ects_catalog",
    "boun_get_instructor_info",
}


@pytest.fixture(scope="module")
def db_path(tmp_path_factory):
    path = tmp_path_factory.mktemp("db") / "boun.sqlite"
    conn = connect(path)
    upsert_departments(conn, TERM, parse_departments(fixture_text("ectsdepsel.html")))
    for fixture, term in [
        ("sch_cmpe.html", TERM),
        ("sch_cmpe_2025_2.html", "2025/2026-2"),
        ("sch_cmpe_2015.html", "2015/2016-1"),
    ]:
        replace_sections(conn, term, "CMPE", parse_schedule(fixture_text(fixture), expected_term=term, expected_short_name="CMPE"))
    insert_quota(conn, parse_quota(fixture_text("quota_ec101.html"), code="EC101", section="01", term=TERM), "2026-11-06T00:00:00Z")
    replace_prerequisites(conn, parse_prerequisites(fixture_text("prereq_math202.html"), code="MATH202"))
    replace_prerequisites(conn, parse_prerequisites(fixture_text("prereq_PHYS201.html"), code="PHYS201"))
    replace_prerequisites(conn, parse_prerequisites(fixture_text("prereq_cmpe492.html"), code="CMPE492"))
    upsert_catalog(conn, [CatalogCourse(code="CMPE362", name="INTRODUCTION TO SIGNAL PROCESSING FOR COMPUTER ENGINEERS",
                                        name_tr="SİNYAL", credits=3, ects=5, tul="3+0+0", bolum_kod=60, syllabus_id=818)])
    conn.close()
    return path


@pytest.fixture
async def client(db_path, monkeypatch):
    monkeypatch.setenv("BOUNMCP_DB", str(db_path))
    async with Client(server.mcp, raise_exceptions=False) as c:
        yield c


@pytest.mark.anyio
async def test_list_tools_all_read_only(client):
    tools = (await client.list_tools()).tools
    assert {t.name for t in tools} == EXPECTED_TOOLS
    assert all(t.annotations is not None and t.annotations.read_only_hint for t in tools)
    assert all(t.title for t in tools)
    prereq = next(t for t in tools if t.name == "boun_check_prerequisites")
    assert "taken" not in prereq.input_schema.get("required", [])


@pytest.mark.anyio
async def test_list_departments_defaults_to_latest_term(client):
    r = await client.call_tool("boun_list_departments", {})
    sc = r.structured_content
    assert sc["term"] == TERM and sc["count"] == 83
    assert {"short_name": "CMPE", "name": "COMPUTER ENGINEERING"} in sc["departments"]


@pytest.mark.anyio
async def test_search_and_details(client):
    r = await client.call_tool("boun_search_courses", {"query": "cmpe 250"})
    assert r.structured_content["courses"][0]["code"] == "CMPE250"
    r = await client.call_tool("boun_search_courses", {"query": "data structures", "department": "CMPE"})
    assert r.is_error is not True
    assert r.structured_content["courses"][0]["code"] == "CMPE250"
    assert r.structured_content["term"] == TERM

    # The sections only carry the English name; the Turkish one comes from the catalog
    r = await client.call_tool("boun_search_courses", {"query": "sinyal"})
    assert {c["code"] for c in r.structured_content["courses"]} == {"CMPE362"}

    d = await client.call_tool("boun_get_course_details", {"code": "cmpe 101"})
    sc = d.structured_content
    assert sc["code"] == "CMPE101" and sc["name"] == "INTRODUCTION TO COMPUTER SCIENCE"
    first = sc["sections"][0]
    assert first["section"] == "01" and first["instructor"] == "ARZUCAN ÖZGÜR TÜRKMEN"
    assert first["meetings"][0] == {"kind": "LEC", "day": "M", "slot": 1, "start": "09:00", "end": "09:50", "room": "BM A2"}
    assert first["exam_date"] == "2026-12-22" and first["exam_slot"] == 3


@pytest.mark.anyio
async def test_details_merges_catalog(client):
    d = await client.call_tool("boun_get_course_details", {"code": "CMPE362"})
    sc = d.structured_content
    assert sc["catalog"]["tul"] == "3+0+0" and sc["catalog"]["name_tr"] == "SİNYAL"
    assert sc["sections"]  # offered this term as well


@pytest.mark.anyio
async def test_unknown_code_actionable_error(client):
    r = await client.call_tool("boun_get_course_details", {"code": "CMPE 999"})
    assert r.is_error is True
    assert "boun_search_courses" in r.content[0].text and "CMPE999" in r.content[0].text


@pytest.mark.anyio
async def test_conflicts(client):
    # CMPE101.01 lectures M1 M2 T3 + labs F3 F4; CMPE150.01 lecture M5 (from fixture)
    r = await client.call_tool("boun_check_schedule_conflicts", {"sections": ["CMPE101.01", "CMPE150.01"]})
    sc = r.structured_content
    assert sc["conflict_hours"] == 0 and sc["conflicts"] == [] and sc["ok"] is True

    # CMPE150.02 LAB 1 (W3 W4) overlaps CMPE586.01 but LAB 2 does not; both finals are 16.12.2026 slot 2
    r = await client.call_tool("boun_check_schedule_conflicts", {"sections": ["cmpe 150.02", "CMPE586.01"]})
    sc = r.structured_content
    assert sc["conflict_hours"] == 0 and sc["ok"] is True and sc["groups"] == ["CMPE150.02 LAB 2"]
    assert sc["conflicts"][0] == {"a": "CMPE150.02", "b": "CMPE586.01", "day": "W", "slot": 3, "kind_a": "LAB 1", "kind_b": "LEC",
                                  "avoidable": True}
    assert sc["sections"] == ["CMPE150.02", "CMPE586.01"]
    dup = await client.call_tool("boun_check_schedule_conflicts", {"sections": ["CMPE150.2", "CMPE586.01", "CMPE150.02"]})
    assert dup.structured_content["sections"] == ["CMPE150.02", "CMPE586.01"] and dup.structured_content["conflict_hours"] == 0
    assert sc["final_clashes"] == [{"a": "CMPE150.02", "b": "CMPE586.01", "date": "2026-12-16", "slot": 2}]

    r = await client.call_tool("boun_check_schedule_conflicts", {"sections": ["CMPE59A.10", "CMPE69A.04"]})
    assert r.structured_content["conflict_hours"] == 4 and r.structured_content["ok"] is False

    bad = await client.call_tool("boun_check_schedule_conflicts", {"sections": ["CMPE101.01"]})
    assert bad.is_error is True

    missing = await client.call_tool("boun_check_schedule_conflicts", {"sections": ["CMPE101.01", "CMPE999.01"]})
    assert missing.is_error is True and "CMPE999" in missing.content[0].text


@pytest.mark.anyio
async def test_prereqs_or_rows(client):
    # MATH202 rows: 'MATH101;MATH131;' and 'MATH201;MATH221;' -> (MATH101 or MATH131) and (MATH201 or MATH221)
    r = await client.call_tool("boun_check_prerequisites", {"code": "MATH202", "taken": ["MATH101", "MATH221"]})
    assert r.structured_content["satisfied"] is True and r.structured_content["missing"] == []
    r = await client.call_tool("boun_check_prerequisites", {"code": "math 202", "taken": ["math101"]})
    assert r.structured_content["satisfied"] is False and r.structured_content["missing"] == ["MATH201"]
    assert r.structured_content["note"] == "course prerequisites not satisfied"
    r = await client.call_tool("boun_check_prerequisites", {"code": "MATH202", "taken": ["MATH201", "MATH221"]})
    assert r.structured_content["satisfied"] is False and r.structured_content["missing"] == ["MATH101"]
    r = await client.call_tool("boun_check_prerequisites", {"code": "PHYS201", "taken": ["PHYS121"]})
    assert r.structured_content["satisfied"] is True
    assert r.structured_content["note"] == "course prerequisites satisfied"
    r = await client.call_tool("boun_check_prerequisites", {"code": "CMPE492", "taken": []})
    assert r.structured_content["found"] is False and r.structured_content["satisfied"] is None
    assert "no prerequisites recorded" in r.structured_content["note"]
    r = await client.call_tool("boun_check_prerequisites", {"code": "ZZZ999"})
    assert r.is_error is True


@pytest.mark.anyio
async def test_quota(client):
    r = await client.call_tool("boun_get_course_quota", {"code": "EC 101"})
    sc = r.structured_content
    assert sc["rows"][0]["current"] == 257 and sc["capacity"] == 195 and sc["section"] == "01"
    none = await client.call_tool("boun_get_course_quota", {"code": "CMPE101"})
    assert none.is_error is True


@pytest.mark.anyio
async def test_offering_history(client):
    r = await client.call_tool("boun_get_course_offering_history", {"code": "CMPE150"})
    sc = r.structured_content
    assert [t["term"] for t in sc["terms"]] == ["2015/2016-1", "2025/2026-2", TERM]
    # two falls but only one spring are ingested: too little to claim a pattern
    assert sc["pattern"] == "unknown" and sc["terms_checked"] == ["2015/2016-1", "2025/2026-2", TERM]
    r = await client.call_tool("boun_get_course_offering_history", {"code": "ZZZ999"})
    assert r.is_error is True


# ------------------------------------------------------------------ curriculum and electives


def _section(code, meetings, exam=None, section="01", name="A COURSE"):
    return Section(
        term=TERM, short_name=code[:4], code=code, section=section, name=name, credits=3, ects=5, instructor="X Y",
        exam_date=exam, exam_slot=1 if exam else None, required_for=[], departments=[], warnings=[],
        meetings=[Meeting(kind=k, idx=i, day=d, slot=n, room="R") for k, i, d, n in meetings],
    )


@pytest.fixture
async def planner(tmp_path, monkeypatch):
    """Small hand-made term: LAB1xx sections in the schedule, HIST/PSYC courses on the HSS list."""
    path = tmp_path / "plan.sqlite"
    conn = connect(path)
    exam = date(2026, 12, 20)
    upsert_departments(conn, TERM, [Department(short_name="CMPE", name="COMPUTER ENGINEERING"),
                                    Department(short_name="HIST", name="HISTORY")])
    others_only = QuotaRow(department="HISTORY", status="ALL", quota=5, current=0)
    insert_quota(conn, Quota(code="HIST102", section="01", term=TERM, capacity=9, open_only_for=[], not_open_for=[],
                             rows=[others_only], found=True), "2026-11-06T00:00:00Z")
    replace_exams(conn, TERM, "final", [ExamRow(code="CMPE443", date=exam, slot=1, time="09:00-12:00", instructor="Y", enrolled=3, room="BMA2")])
    replace_exams(conn, TERM, "excuse", [ExamRow(code="MATH101", date=exam, slot=2, time="12:30-15:00", instructor="Z", enrolled=None, room="")])
    replace_sections(conn, TERM, "CMPE", [
        _section("CMPE443", [("LEC", 1, "M", 1), ("LAB", 1, "T", 6), ("LAB", 2, "T", 7)], exam),
        _section("CMPE480", [("LEC", 1, "F", 1)]),
    ])
    replace_sections(conn, TERM, "HIST", [
        _section("HIST101", [("LEC", 1, "T", 6), ("LEC", 1, "T", 7)]),  # hits both lab groups
        _section("HIST102", [("LEC", 1, "T", 5), ("LEC", 1, "T", 6)]),  # hits lab group 1 only
        _section("HIST103", [("LEC", 1, "M", 1)]),  # hits the lecture
        _section("HIST104", [("LEC", 1, "W", 1)], exam),  # same final slot
        _section("HIST105", [("LEC", 1, "W", 2)], name="FILM AND HISTORY"),
        _section("HIST106", [("LEC", 1, "W", 3), ("PS", 1, "M", 1), ("PS", 2, "F", 9)]),  # own PS 1 clashes
        _section("HIST999", [("LEC", 1, "W", 4)]),  # not on the list
    ])
    replace_hss_list(conn, HssList(source="hss.pdf", list_date=date(2025, 9, 15), courses=[
        HssCourse(code=f"HIST10{i}", name="H", department="HISTORY", credits=3, ects=5, prereq_note=None, description=None)
        for i in range(1, 7)
    ]))
    replace_prerequisites(conn, Prerequisites(
        code="HIST105", groups=[["HIST001"]], alternatives=[], conditions=None, corequisites=[], found=True))
    replace_prerequisites(conn, Prerequisites(
        code="IE306", groups=[], alternatives=[["IE256", "MATH343"]], conditions=None, corequisites=[], found=True))
    conn.close()
    monkeypatch.setenv("BOUNMCP_DB", str(path))
    async with Client(server.mcp, raise_exceptions=False) as c:
        yield c


@pytest.mark.anyio
async def test_hss_options_that_fit_the_schedule(planner):
    r = await planner.call_tool("boun_get_elective_options", {"current_sections": ["CMPE443.01"]})
    sc = r.structured_content
    found = {c["code"]: c["sections"][0]["groups"] for c in sc["courses"]}
    assert found == {
        "HIST102": ["CMPE443.01 LAB 2"],
        "HIST105": ["CMPE443.01 LAB 1"],
        "HIST106": ["CMPE443.01 LAB 1", "HIST106.01 PS 2"],
    }
    assert sc["hidden_conflicts"] == 3 and sc["total"] == 3 and sc["list_date"] == "2025-09-15"
    assert sc["courses"][0]["sections"][0]["times"] == ["T 13:00-14:50 R"]


@pytest.mark.anyio
async def test_hss_options_query_taken_and_limit(planner):
    r = await planner.call_tool("boun_get_elective_options", {"query": "film"})
    assert [c["code"] for c in r.structured_content["courses"]] == ["HIST105"]
    r = await planner.call_tool("boun_get_elective_options", {"taken": ["hist 101"], "limit": 2})
    sc = r.structured_content
    assert [c["code"] for c in sc["courses"]] == ["HIST102", "HIST103"]
    assert sc["total"] == 4 and sc["hidden_unmet_prerequisites"] == 1
    assert sc["others"] == ["HIST104 A COURSE", "HIST106 A COURSE"]


@pytest.mark.anyio
async def test_elective_pool_errors_name_the_fix(planner, client):
    r = await planner.call_tool("boun_get_elective_options", {"pool": "CC"})
    assert r.is_error is True and "pass department" in r.content[0].text
    r = await planner.call_tool("boun_get_elective_options", {"pool": "CMPE", "department": "CMPE"})
    assert [c["code"] for c in r.structured_content["courses"]] == ["CMPE480"]  # 443 is not an elective


@pytest.mark.anyio
async def test_hss_list_not_ingested(client):
    r = await client.call_tool("boun_get_elective_options", {})
    assert r.is_error is True and "bounmcp-ingest hss" in r.content[0].text
    d = await client.call_tool("boun_get_course_details", {"code": "CMPE362"})
    assert d.structured_content["hss_elective"] is None


@pytest.mark.anyio
async def test_remaining_courses(planner):
    r = await planner.call_tool("boun_get_remaining_courses", {
        "taken": ["math 101", "CMPE343", "CMPE142", "HIST101", "ZZZ999"], "version": "pre-2025"})
    sc = r.structured_content
    assert sc["slots_total"] == 44 and sc["slots_filled"] == 4 and sc["not_counted"] == ["ZZZ999"]
    assert {"semester": 4, "slot": "CMPE240", "course": "CMPE142"} in sc["completed"]
    hss = next(e for e in sc["electives"] if e["pool"] == "HSS")
    assert hss["count"] == 1
    required = {c["code"]: c for c in sc["required"]}
    assert required["CMPE443"]["can_take_now"] is True  # CMPE240 is covered by its replacement CMPE142
    assert required["CMPE150"]["can_take_now"] is False  # not offered in this small term
    ie306 = required["IE306"]["options"][0]
    assert ie306["missing"] == ["IE256"] and "sources disagree" in ie306["conditions"]


@pytest.mark.anyio
async def test_curriculum_tool(client):
    r = await client.call_tool("boun_get_curriculum", {})
    sc = r.structured_content
    assert len(sc["semesters"]) == 8 and sc["semesters"][0]["slots"][0]["code"] == "MATH101"
    assert {p["pool"]: p["slots"] for p in sc["pools"]}["HSS"] == 2
    r = await client.call_tool("boun_get_curriculum", {"department": "EE"})
    assert r.is_error is True and "CMPE 2025" in r.content[0].text


@pytest.mark.anyio
async def test_elective_options_hide_other_departments_quotas(planner):
    r = await planner.call_tool("boun_get_elective_options", {"department": "CMPE"})
    sc = r.structured_content
    assert "HIST102" not in [c["code"] for c in sc["courses"]] and sc["hidden_no_quota"] == 1
    r = await planner.call_tool("boun_get_elective_options", {"department": "HIST", "query": "HIST102"})
    assert r.structured_content["courses"][0]["sections"][0]["registration"] == "open"
    r = await planner.call_tool("boun_get_elective_options", {"department": "NOPE"})
    assert r.is_error is True and "boun_list_departments" in r.content[0].text


@pytest.mark.anyio
async def test_plan_semester_fills_pools_and_explains_exclusions(planner):
    r = await planner.call_tool("boun_plan_semester", {
        "courses": ["CMPE443", "CMPE480", "HSS", "CMPE999", "HIST105"], "department": "CMPE", "taken": ["MATH101"]})
    sc = r.structured_content
    assert {e["course"]: e["reason"] for e in sc["excluded"]} == {
        "CMPE999": f"not offered in {TERM} (usual pattern: unknown)", "HIST105": "missing prerequisites: HIST001"}
    plan = sc["plans"][0]
    # HIST101 hits both labs, 102 has no quota, 103 hits the lecture, 104 the final: only 106 fits
    assert [s["section"] for s in plan["sections"]] == ["CMPE443.01", "CMPE480.01", "HIST106.01"]
    assert plan["electives"][0]["picked"] == "HIST106.01" and plan["conflict_hours"] == 0
    hist = plan["sections"][2]
    assert hist["pool"] == "HSS" and hist["times"] == ["W 11:00-11:50 R", "PS 2 F 17:00-17:50 R"]
    assert sc["search_complete"] is True


@pytest.mark.anyio
async def test_plan_semester_free_days_and_conflict_limit(planner):
    r = await planner.call_tool("boun_plan_semester", {"courses": ["CMPE443", "CMPE480"], "free_days": ["F"]})
    assert r.structured_content["excluded"] == [{"course": "CMPE480", "reason": "every section meets on F"}]
    both = {"courses": ["CMPE443", "HIST103"]}  # same lecture hour
    r = await planner.call_tool("boun_plan_semester", {**both, "max_conflicts": 0})
    assert all(len(p["sections"]) == 1 and len(p["left_out"]) == 1 for p in r.structured_content["plans"])
    r = await planner.call_tool("boun_plan_semester", both)
    plan = r.structured_content["plans"][0]
    assert plan["conflict_hours"] == 1 and plan["conflicts"] == ["M slot 1 (09:00): CMPE443.01 / HIST103.01"]


@pytest.mark.anyio
async def test_exam_tools(planner):
    r = await planner.call_tool("boun_get_final_exam", {"code": "CMPE443"})
    exam = r.structured_content["exams"][0]
    assert (exam["date"], exam["time"], exam["rooms"]) == ("2026-12-20", "09:00-12:00", ["BMA2"])
    r = await planner.call_tool("boun_get_my_exam_calendar", {"sections": ["CMPE443.01", "HIST104.01", "CMPE480.01"]})
    sc = r.structured_content
    assert sc["clashes"] == ["CMPE443.01 / HIST104.01: 2026-12-20 09:00-12:00"]
    assert sc["busy_days"] == ["2026-12-20: 2 exams"] and sc["without_exam"] == ["CMPE480.01"]
    r = await planner.call_tool("boun_get_excuse_exams", {"code": "math 101"})
    assert r.structured_content["exams"][0]["time"] == "12:30-15:00"


@pytest.mark.anyio
async def test_room_tools(client):
    r = await client.call_tool("boun_get_room_schedule", {"room": "bma2"})
    sc = r.structured_content
    assert sc["room"] == "BM A2" and sc["meetings"][0]["day"] == "M"
    first = sc["meetings"][0]
    slot = int(first["time"][:2]) - 8
    r = await client.call_tool("boun_find_empty_room", {"day": "M", "slot": slot, "building": "BM"})
    assert "BM A2" not in r.structured_content["rooms"]
    r = await client.call_tool("boun_get_room_schedule", {"room": "BM Z9"})
    assert r.is_error is True and "BM A2" in r.content[0].text


@pytest.mark.anyio
async def test_alternative_sections_and_catalog(client):
    r = await client.call_tool("boun_find_alternative_sections", {"section": "CMPE150.01"})
    sc = r.structured_content
    assert "CMPE150.01" not in [a["section"] for a in sc["alternatives"]] and sc["alternatives"]
    r = await client.call_tool("boun_get_ects_catalog", {"department": "cmpe"})
    assert r.structured_content["courses"][0]["code"] == "CMPE362" and r.structured_content["courses"][0]["offered"] is True
    r = await client.call_tool("boun_get_ects_catalog", {"department": "CMPE", "min_ects": 20})
    assert r.is_error is True


@pytest.mark.anyio
async def test_moved_exam_and_friday_hours(tmp_path, monkeypatch):
    """The published schedule overrides an older date, and its printed hours beat the usual ones."""
    path = tmp_path / "moved.sqlite"
    conn = connect(path)
    replace_sections(conn, TERM, "CMPE", [_section("CMPE443", [("LEC", 1, "M", 1)], date(2026, 12, 17))])
    replace_exams(conn, TERM, "final", [
        ExamRow(code="CMPE443", date=date(2026, 12, 18), slot=3, time="18:00-21:00", instructor="Y", enrolled=1, room="BMA4")])
    assert sync_exam_dates(conn, TERM) == 1 and sync_exam_dates(conn, TERM) == 0
    conn.close()
    monkeypatch.setenv("BOUNMCP_DB", str(path))
    async with Client(server.mcp, raise_exceptions=False) as c:
        r = await c.call_tool("boun_get_final_exam", {"code": "CMPE443"})
        exam = r.structured_content["exams"][0]
        assert (exam["date"], exam["time"], exam["rooms"]) == ("2026-12-18", "18:00-21:00", ["BMA4"])
        d = await c.call_tool("boun_get_course_details", {"code": "CMPE443"})
        assert d.structured_content["sections"][0]["exam_date"] == "2026-12-18"


@pytest.mark.anyio
async def test_instructor_info_over_terms(client):
    r = await client.call_tool("boun_get_instructor_info", {"name": "gungor tunga"})
    sc = r.structured_content
    assert [p["instructor"] for p in sc["instructors"]] == ["TUNGA GÜNGÖR"]
    courses = {c["code"]: c for c in sc["instructors"][0]["courses"]}
    assert courses["CMPE300"]["sections_now"] == ["CMPE300.01"] and TERM in courses["CMPE300"]["terms"]
    assert "CMPE690" not in courses
    r = await client.call_tool("boun_get_instructor_info", {"name": "Nobody Here"})
    assert r.is_error is True and "surname" in r.content[0].text


async def _ask(path, monkeypatch, sections, tool, args):
    conn = connect(path)
    upsert_departments(conn, TERM, [Department(short_name="CMPE", name="COMPUTER ENGINEERING")])
    by_dept = {}
    for s in sections:
        by_dept.setdefault(s.short_name, []).append(s)
    for dept, group in by_dept.items():
        replace_sections(conn, TERM, dept, group)
    conn.close()
    monkeypatch.setenv("BOUNMCP_DB", str(path))
    async with Client(server.mcp, raise_exceptions=False) as c:
        return (await c.call_tool(tool, args)).structured_content


@pytest.mark.anyio
async def test_free_day_hides_the_dropped_lab_group(tmp_path, monkeypatch):
    course = _section("CMPE443", [("LEC", 1, "M", 1), ("LAB", 1, "T", 6), ("LAB", 2, "F", 7)])
    for args in ({"courses": ["CMPE443"]}, {"courses": ["CMPE999"], "keep_sections": ["CMPE443.01"]}):
        sc = await _ask(tmp_path / "a.sqlite", monkeypatch, [course], "boun_plan_semester", {**args, "free_days": ["F"]})
        assert sc["plans"][0]["sections"][0]["times"] == ["M 09:00-09:50 R", "LAB 1 T 14:00-14:50 R"]
        assert "cannot avoid" not in sc["note"]


@pytest.mark.anyio
async def test_kept_section_on_a_free_day_is_reported(tmp_path, monkeypatch):
    sections = [_section("CMPE443", [("LEC", 1, "F", 1)]), _section("CMPE480", [("LEC", 1, "M", 1)])]
    sc = await _ask(tmp_path / "a.sqlite", monkeypatch, sections, "boun_plan_semester",
                    {"courses": ["CMPE480"], "keep_sections": ["CMPE443.01", "cmpe443.1"], "free_days": ["F"]})
    assert [s["section"] for s in sc["plans"][0]["sections"]] == ["CMPE443.01", "CMPE480.01"]
    assert "CMPE443.01 cannot avoid F" in sc["note"]


@pytest.mark.anyio
async def test_only_one_management_pool_course_is_offered(tmp_path, monkeypatch):
    sections = [_section("AD403", [("LEC", 1, "M", 1)]), _section("AD407", [("LEC", 1, "T", 1)]), _section("EE313", [("LEC", 1, "W", 1)])]
    path = tmp_path / "a.sqlite"
    sc = await _ask(path, monkeypatch, sections, "boun_plan_semester", {"courses": ["CC", "CC"], "department": "CMPE"})
    assert [s["section"] for s in sc["plans"][0]["sections"]] == ["AD403.01", "EE313.01"]
    for have in ({"taken": ["AD403"]}, {"current_sections": ["AD403.01"]}):
        sc = await _ask(path, monkeypatch, sections, "boun_get_elective_options", {"pool": "CC", "department": "CMPE", **have})
        assert [c["code"] for c in sc["courses"]] == ["EE313"]


@pytest.mark.anyio
async def test_overlap_with_the_chosen_group_is_not_avoidable(tmp_path, monkeypatch):
    sections = [_section("CMPE481", [("LAB", 1, "Th", 5), ("LAB", 1, "Th", 6), ("LAB", 2, "Th", 5)]),
                _section("CMPE480", [("LEC", 1, "Th", 5), ("LEC", 1, "Th", 6)])]
    sc = await _ask(tmp_path / "a.sqlite", monkeypatch, sections, "boun_check_schedule_conflicts", {"sections": ["CMPE481.01", "CMPE480.01"]})
    assert sc["conflict_hours"] == 1 and sc["groups"] == ["CMPE481.01 LAB 2"]
    assert [(c["slot"], c["kind_a"], c["avoidable"]) for c in sc["conflicts"]] == [(5, "LAB 2", False), (6, "LAB 1", True)]


@pytest.mark.anyio
async def test_cell_with_two_rooms_occupies_both(tmp_path, monkeypatch):
    course = _section("CMPE443", [("LEC", 1, "M", 1), ("LEC", 1, "T", 1), ("LEC", 1, "W", 1)])
    for meeting, room in zip(course.meetings, ["ET B513,ET B513", "ET B509", "N/A"], strict=True):
        meeting.room = room
    path = tmp_path / "a.sqlite"
    sc = await _ask(path, monkeypatch, [course], "boun_find_empty_room", {"day": "M", "slot": 1})
    assert sc["rooms"] == ["ET B509"]
    sc = await _ask(path, monkeypatch, [course], "boun_get_room_schedule", {"room": "et b513"})
    assert len(sc["meetings"]) == 1


def test_surname_matches_whole_words_only():
    assert has_surname("OĞUZ AK", "AK") and has_surname("ZEYNEP ATAY GÖK", "ATAY GÖK")
    assert not has_surname("YAVUZ AKPINAR", "AK") and not has_surname("OĞUZ AK", "")


@pytest.mark.anyio
async def test_synthesis_is_not_a_thesis(tmp_path, monkeypatch):
    sections = [_section("EE574", [], name="NETWORK SYNTHESIS"), _section("EE690", [], name="MS THESIS"), _section("EE590", [], name="DIRECTED STUDY")]
    sc = await _ask(tmp_path / "a.sqlite", monkeypatch, sections, "boun_get_instructor_info", {"name": "X Y"})
    assert [c["code"] for c in sc["instructors"][0]["courses"]] == ["EE574"]


def test_curriculum_notes_name_existing_tools():
    for path in Path(server.__file__).parent.joinpath("curricula").glob("*.json"):
        assert set(re.findall(r"boun_\w+", path.read_text("utf-8"))) <= EXPECTED_TOOLS
