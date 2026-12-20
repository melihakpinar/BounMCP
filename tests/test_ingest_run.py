import httpx
import pytest

from bounmcp.db import connect, exams, get_catalog_course, get_prerequisites, get_quota, get_sections
from bounmcp.ingest.http import RegClient
from bounmcp.ingest.run import _slug, run_catalog_ingest, run_exam_ingest, run_schedule_ingest

from .conftest import fixture_bytes

TERM = "2026/2027-1"


def _schedule_handler(req: httpx.Request) -> httpx.Response:
    path = req.url.path
    if "ectsdepsel" in path:
        return httpx.Response(200, content=fixture_bytes("ectsdepsel.html"))
    if "sch.asp" in path:
        if req.url.params.get("kisaadi") == "CMPE":
            return httpx.Response(200, content=fixture_bytes("sch_cmpe.html"))
        return httpx.Response(200, content=fixture_bytes("sch_cmpe_nobolum.html"))
    if "quotasearch" in path:
        return httpx.Response(200, content=fixture_bytes("quota_cmpe362.html"))
    if "prerequisitecheck" in path:
        if req.url.params.get("code") == "202":
            return httpx.Response(200, content=fixture_bytes("prereq_math202.html"))
        return httpx.Response(200, content=fixture_bytes("prereq_cmpe492.html"))
    return httpx.Response(404)


def _client(tmp_path, handler):
    return RegClient(tmp_path, transport=httpx.MockTransport(handler), sleep=lambda s: None)


def test_schedule_ingest_filters_and_counts(tmp_path):
    requests: list[str] = []

    def handler(req):
        requests.append(req.url.path + "?" + str(req.url.params))
        return _schedule_handler(req)

    conn = connect(":memory:")
    stats = run_schedule_ingest(
        _client(tmp_path, handler), conn, TERM, {"CMPE"}, with_quotas=True, with_prereqs=True, log=lambda m: None
    )
    assert stats.departments == 83
    assert stats.sections == 98
    assert stats.quotas == 98
    assert stats.prereqs == len({s["code"] for s in _all_sections(conn)})
    assert stats.fallbacks == 0
    assert sum(1 for r in requests if "sch.asp" in r) == 1           # only CMPE fetched
    assert get_sections(conn, "CMPE101", TERM)
    assert get_quota(conn, "CMPE362", "01", TERM)["capacity"] == 42
    assert get_prerequisites(conn, "CMPE492")["found"] is False


def test_schedule_ingest_without_filter_fetches_every_pair(tmp_path):
    requests: list[str] = []

    def handler(req):
        requests.append(req.url.path)
        return _schedule_handler(req)

    conn = connect(":memory:")
    stats = run_schedule_ingest(
        _client(tmp_path, handler), conn, TERM, None, with_quotas=False, with_prereqs=False, log=lambda m: None
    )
    assert sum(1 for r in requests if "sch.asp" in r) == 83
    assert stats.sections == 98 and stats.quotas == 0 and stats.prereqs == 0


def test_schedule_ingest_counts_fallback(tmp_path):
    def handler(req):
        if "ectsdepsel" in req.url.path:
            return httpx.Response(200, content=fixture_bytes("ectsdepsel.html"))
        return httpx.Response(200, content=fixture_bytes("sch_cmpe_badterm.html"))

    conn = connect(":memory:")
    stats = run_schedule_ingest(
        _client(tmp_path, handler), conn, "2026/2027-2", {"CMPE"}, with_quotas=False, with_prereqs=False, log=lambda m: None
    )
    assert stats.fallbacks == 1 and stats.sections == 0


def test_schedule_ingest_rejects_malformed_term(tmp_path):
    conn = connect(":memory:")
    with pytest.raises(ValueError, match="YYYY/YYYY-N"):
        run_schedule_ingest(
            _client(tmp_path, _schedule_handler), conn, "2026-2027-1", None, with_quotas=False, with_prereqs=False, log=lambda m: None
        )


def _all_sections(conn):
    return [dict(r) for r in conn.execute("select code from section").fetchall()]


def test_catalog_ingest_paginates(tmp_path):
    item1 = {"dersStokKod": 1, "ders": "CMPE 362", "ad": "SIG", "adTurkce": "S", "kredi": 3.0, "ects": 5.0,
             "tul": "3+0+0", "bolumKod": 60, "dersAcik": True, "syllabusId": 818, "syllabusMevcut": True,
             "syllabusYayinda": False}
    item2 = {"dersStokKod": 2, "ders": "EE  212", "ad": "X", "adTurkce": "Y", "kredi": 4.0, "ects": 6.0,
             "tul": "", "bolumKod": 61, "dersAcik": True, "syllabusId": None, "syllabusMevcut": False,
             "syllabusYayinda": False}
    pages = {
        1: {"items": [item1], "totalCount": 2, "page": 1, "pageSize": 1, "totalPages": 2},
        2: {"items": [item2], "totalCount": 2, "page": 2, "pageSize": 1, "totalPages": 2},
    }
    seen = []

    def handler(req):
        seen.append(dict(req.url.params))
        return httpx.Response(200, json=pages[int(req.url.params["page"])])

    conn = connect(":memory:")
    assert run_catalog_ingest(_client(tmp_path, handler), conn, None, page_size=1, log=lambda m: None) == 2
    assert seen[0]["pageSize"] == "1" and "bolumKod" not in seen[0]
    assert get_catalog_course(conn, "EE212")["name"] == "X"
    assert get_catalog_course(conn, "CMPE362")["syllabus_id"] == 818


def test_catalog_ingest_passes_bolum_kod(tmp_path):
    seen = []

    def handler(req):
        seen.append(dict(req.url.params))
        return httpx.Response(200, json={"items": [], "totalCount": 0, "page": 1, "pageSize": 100, "totalPages": 0})

    conn = connect(":memory:")
    assert run_catalog_ingest(_client(tmp_path, handler), conn, 60, log=lambda m: None) == 0
    assert seen == [{"page": "1", "pageSize": "100", "bolumKod": "60"}]


def test_duplicate_short_name_pages_are_merged(tmp_path):
    """TRM appears three times in ectsdepsel with different bolum names; sections of all pages must survive."""
    def handler(req):
        if "ectsdepsel" in req.url.path:
            return httpx.Response(200, content=fixture_bytes("ectsdepsel.html"))
        if "sch.asp" in req.url.path and req.url.params.get("kisaadi") == "TRM":
            if req.url.params.get("bolum") == "TOURISM MANAGEMENT":
                return httpx.Response(200, content=fixture_bytes("sch_cmpe.html"))
            if req.url.params.get("bolum") == "SUSTAINABLE TOURISM MANAGEMENT":
                return httpx.Response(200, content=fixture_bytes("sch_cmpe_2025_2.html").replace(b"2025/2026-2", b"2026/2027-1"))
        return httpx.Response(200, content=fixture_bytes("sch_cmpe_nobolum.html"))

    conn = connect(":memory:")
    stats = run_schedule_ingest(_client(tmp_path, handler), conn, TERM, {"TRM"}, with_quotas=False, with_prereqs=False, log=lambda m: None)
    codes = {r[0] for r in conn.execute("select code||'.'||section from section where short_name='TRM'")}
    assert len(codes) == stats.sections
    assert len(codes) > 98                       # both pages contributed, not just the last one
    assert "CMPE101.01" in codes


def test_one_broken_department_does_not_abort_run(tmp_path):
    def handler(req):
        if "ectsdepsel" in req.url.path:
            return httpx.Response(200, content=fixture_bytes("ectsdepsel.html"))
        if "sch.asp" in req.url.path:
            if req.url.params.get("kisaadi") == "EE":
                return httpx.Response(200, content=b"<html>Semester   :</td><td>2026/2027-1</td><tr class='schtitle'><td>Garbage</td></tr></html>")
            if req.url.params.get("kisaadi") == "CMPE":
                return httpx.Response(200, content=fixture_bytes("sch_cmpe.html"))
        if "quotasearch" in req.url.path:
            return httpx.Response(404)
        return httpx.Response(200, content=fixture_bytes("sch_cmpe_nobolum.html"))

    conn = connect(":memory:")
    stats = run_schedule_ingest(_client(tmp_path, handler), conn, TERM, {"EE", "CMPE"}, with_quotas=True, with_prereqs=False, log=lambda m: None)
    assert stats.sections == 98 and stats.errors >= 1 and stats.quotas == 0


def test_slug_is_turkish_aware():
    assert _slug("Işık Üniversitesi") == "isik-universitesi"
    assert _slug("COMPUTER ENGINEERING") == "computer-engineering"


def test_snapshot_names_are_deterministic(tmp_path):
    conn = connect(":memory:")
    run_schedule_ingest(_client(tmp_path, _schedule_handler), conn, TERM, {"CMPE"}, with_quotas=False, with_prereqs=False, log=lambda m: None)
    names = sorted(p.name for p in (tmp_path / "2026-2027-1").glob("sch_CMPE_*.html"))
    assert names == ["sch_CMPE_computer-engineering.html"]


def _exam_handler(final: str, excuse: str):
    def handler(req):
        return httpx.Response(200, content=(excuse if req.url.params.get("p") == "ex" else final).encode())

    return handler


def _exam_page(term: str, day: str = "") -> str:
    rows = f"<h2>{day}</h2><h2>SLOT 2 (12:00-15:00)</h2><table><tr><td>CMPE 101</td><td>ÖZGÜR TÜRKMEN (9)</td><td>NH101</td></tr></table>"
    return f"<h1>{term}</h1>{rows if day else ''}"


def test_final_dates_reach_sections_whatever_the_excuse_page_says(tmp_path):
    conn = connect(":memory:")
    run_schedule_ingest(_client(tmp_path, _schedule_handler), conn, TERM, {"CMPE"}, with_quotas=False, with_prereqs=False, log=lambda m: None)
    for excuse in (_exam_page("2025/2026-2"), "<h1>not announced</h1>"):
        conn.execute("UPDATE section SET exam_date = '2026-12-01'")
        counts = run_exam_ingest(_client(tmp_path, _exam_handler(_exam_page(TERM, "23/12/2026"), excuse)), conn, log=lambda m: None)
        assert counts["moved"] >= 1
        assert get_sections(conn, "CMPE101", TERM)[0]["exam_date"] == "2026-12-23"


def test_empty_final_page_keeps_the_stored_schedule(tmp_path):
    conn = connect(":memory:")
    run_exam_ingest(_client(tmp_path, _exam_handler(_exam_page(TERM, "23/12/2026"), _exam_page(TERM))), conn, log=lambda m: None)
    counts = run_exam_ingest(_client(tmp_path, _exam_handler(_exam_page(TERM), _exam_page(TERM))), conn, log=lambda m: None)
    assert "final" not in counts and len(exams(conn, TERM, "final")) == 1


def test_schedule_ingest_does_not_restore_an_older_exam_date(tmp_path):
    conn = connect(":memory:")
    run_exam_ingest(_client(tmp_path, _exam_handler(_exam_page(TERM, "01/12/2026"), _exam_page(TERM))), conn, log=lambda m: None)
    run_schedule_ingest(_client(tmp_path, _schedule_handler), conn, TERM, {"CMPE"}, with_quotas=False, with_prereqs=False, log=lambda m: None)
    assert get_sections(conn, "CMPE101", TERM)[0]["exam_date"] == "2026-12-22"  # what the schedule page says now
