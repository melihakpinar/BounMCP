import pytest
from mcp import Client

from bounmcp import server
from bounmcp.db import (
    connect,
    insert_quota,
    replace_prerequisites,
    replace_sections,
    upsert_catalog,
    upsert_departments,
)
from bounmcp.ingest.parse_departments import parse_departments
from bounmcp.ingest.parse_prereq import parse_prerequisites
from bounmcp.ingest.parse_quota import parse_quota
from bounmcp.ingest.parse_schedule import parse_schedule
from bounmcp.models import CatalogCourse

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

    # CMPE150.02 lab W3 W4 overlaps CMPE586.01, and both finals are 16.12.2026 slot 2
    r = await client.call_tool("boun_check_schedule_conflicts", {"sections": ["cmpe 150.02", "CMPE586.01"]})
    sc = r.structured_content
    assert sc["conflict_hours"] == 2 and sc["ok"] is True
    assert sc["conflicts"][0] == {"a": "CMPE150.02", "b": "CMPE586.01", "day": "W", "slot": 3, "kind_a": "LAB 1", "kind_b": "LEC"}
    assert sc["sections"] == ["CMPE150.02", "CMPE586.01"]
    dup = await client.call_tool("boun_check_schedule_conflicts", {"sections": ["CMPE150.2", "CMPE586.01", "CMPE150.02"]})
    assert dup.structured_content["sections"] == ["CMPE150.02", "CMPE586.01"] and dup.structured_content["conflict_hours"] == 2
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
    assert sc["pattern"] == "every term"
    r = await client.call_tool("boun_get_course_offering_history", {"code": "CMPE250"})
    assert r.structured_content["pattern"] == "fall only"
    r = await client.call_tool("boun_get_course_offering_history", {"code": "ZZZ999"})
    assert r.is_error is True
