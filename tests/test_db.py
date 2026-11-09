import pytest

from bounmcp.db import (
    connect,
    get_catalog_course,
    get_prerequisites,
    get_quota,
    get_sections,
    insert_quota,
    latest_term,
    list_departments,
    offering_history,
    replace_prerequisites,
    replace_sections,
    search_sections,
    tr_fold,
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


@pytest.fixture
def conn():
    c = connect(":memory:")
    yield c
    c.close()


def _cmpe(term=TERM, fixture="sch_cmpe.html"):
    return parse_schedule(fixture_text(fixture), expected_term=term, expected_short_name="CMPE")


def test_tr_fold():
    assert tr_fold("İNCİ MELİHA BAYTAŞ") == "inci meliha baytas"
    assert tr_fold("Işık") == "isik"
    assert tr_fold("ÖZGÜR") == "ozgur"


def test_roundtrip_sections_and_search(conn):
    replace_sections(conn, TERM, "CMPE", _cmpe())
    hits = search_sections(conn, "ozgur", TERM, None, 10)
    assert any(h["code"] == "CMPE101" for h in hits)
    hits = search_sections(conn, "data struct", TERM, "CMPE", 10)
    assert hits and hits[0]["code"] == "CMPE250"
    assert [h["code"] for h in search_sections(conn, "cmpe 250", TERM, None, 10)] == ["CMPE250"]
    assert search_sections(conn, "CMPE 250", TERM, None, 10)[0]["section"] == "01"
    hits = search_sections(conn, "cmpe25", TERM, None, 10)
    assert {h["code"] for h in hits} >= {"CMPE250"}
    det = get_sections(conn, "CMPE101", TERM)
    assert det[0]["section"] == "01" and det[0]["instructor"] == "ARZUCAN ÖZGÜR TÜRKMEN"
    assert det[0]["meetings"][0] == {"kind": "LEC", "idx": 1, "day": "M", "slot": 1, "room": "BM A2"}
    assert det[0]["exam_date"] == "2026-12-22" and det[0]["exam_slot"] == 3
    assert get_sections(conn, "CMPE999", TERM) == []


def test_replace_is_idempotent(conn):
    secs = _cmpe()
    replace_sections(conn, TERM, "CMPE", secs)
    replace_sections(conn, TERM, "CMPE", secs)
    assert conn.execute("select count(*) from section").fetchone()[0] == len(secs)
    assert conn.execute("select count(*) from section_fts").fetchone()[0] == len(secs)


def test_same_section_on_two_department_pages_moves_instead_of_failing(conn):
    secs = _cmpe()
    replace_sections(conn, TERM, "CMPE", secs)
    replace_sections(conn, TERM, "SWE", secs[:1])          # YADYOK-style page listing another prefix's course
    rows = conn.execute("select short_name from section where code = ? and section = ?",
                        (secs[0].code, secs[0].section)).fetchall()
    assert [r[0] for r in rows] == ["SWE"]
    assert conn.execute("select count(*) from section").fetchone()[0] == len(secs)
    assert conn.execute("select count(*) from section_fts").fetchone()[0] == len(secs)


def test_latest_term_and_history(conn):
    replace_sections(conn, "2015/2016-1", "CMPE", _cmpe("2015/2016-1", "sch_cmpe_2015.html"))
    replace_sections(conn, "2025/2026-2", "CMPE", _cmpe("2025/2026-2", "sch_cmpe_2025_2.html"))
    replace_sections(conn, TERM, "CMPE", _cmpe())
    assert latest_term(conn) == TERM
    hist = offering_history(conn, "CMPE150")
    assert [h["term"] for h in hist] == ["2015/2016-1", "2025/2026-2", TERM]
    assert hist[-1]["sections"] >= 1 and hist[-1]["instructors"]


def test_departments_roundtrip(conn):
    deps = parse_departments(fixture_text("ectsdepsel.html"))
    upsert_departments(conn, TERM, deps)
    upsert_departments(conn, TERM, deps)
    rows = list_departments(conn, TERM)
    assert len(rows) == 83 and {"short_name": "CMPE", "name": "COMPUTER ENGINEERING"} in rows


def test_quota_and_prereq_roundtrip(conn):
    q = parse_quota(fixture_text("quota_ec101.html"), code="EC101", section="01", term=TERM)
    insert_quota(conn, q, "2026-11-06T00:00:00Z")
    insert_quota(conn, q, "2026-11-07T00:00:00Z")
    got = get_quota(conn, "EC101", "01", TERM)
    assert got["rows"][0]["current"] == 257 and got["scraped_at"] == "2026-11-07T00:00:00Z"
    assert got["capacity"] == 195 and "ECONOMICS" in got["open_only_for"]
    assert get_quota(conn, "ZZZ999", "01", TERM) is None

    replace_prerequisites(conn, parse_prerequisites(fixture_text("prereq_math202.html"), code="MATH202"))
    p = get_prerequisites(conn, "MATH202")
    assert p["groups"] == [["MATH101", "MATH131"], ["MATH201", "MATH221"]] and p["found"] is True
    replace_prerequisites(conn, parse_prerequisites(fixture_text("prereq_cmpe492.html"), code="CMPE492"))
    assert get_prerequisites(conn, "CMPE492")["found"] is False
    assert get_prerequisites(conn, "NOPE101") is None


def test_catalog_roundtrip(conn):
    c = CatalogCourse(code="CMPE362", name="SIG", name_tr="S", credits=3, ects=5, tul="3+0+0", bolum_kod=60, syllabus_id=818)
    upsert_catalog(conn, [c])
    upsert_catalog(conn, [c.model_copy(update={"name": "SIGNALS"})])
    assert get_catalog_course(conn, "CMPE362")["name"] == "SIGNALS"
    assert conn.execute("select count(*) from catalog_course").fetchone()[0] == 1
