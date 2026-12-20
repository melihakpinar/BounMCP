from datetime import date

import pytest

from bounmcp.db import connect, hss_courses, replace_hss_list
from bounmcp.ingest import cli
from bounmcp.ingest.parse_hss import parse_hss_pdf

from .conftest import FIXTURES

PDF = FIXTURES / "hss_list.pdf"  # pages 1 and 38 of the full list of November 2026


@pytest.fixture(scope="module")
def hss():
    return parse_hss_pdf(PDF)


def test_columns_are_split_by_position(hss):
    first = hss.courses[0]
    assert (first.code, first.name, first.department) == ("AD409", "BUSINESS ETHICS", "MANAGEMENT")
    assert (first.credits, first.ects, first.prereq_note) == (3.0, 6.0, "Senior standing veya Consent")
    assert first.description.startswith("An interdisciplinary approach") and first.description.endswith("conscientiousness.")


def test_multi_line_cells_and_empty_prerequisite(hss):
    ae = next(c for c in hss.courses if c.code == "AE221")
    assert ae.department == "SCHOOL OF FOREIGN LANGUAGES" and ae.prereq_note is None


def test_header_skipped_and_wide_prerequisite_stays_in_its_column(hss):
    codes = [c.code for c in hss.courses]
    assert "CODE" not in codes and len(codes) == 35
    psy = next(c for c in hss.courses if c.code == "PSY364")
    assert psy.ects is not None and psy.prereq_note == "(PSY 101 or PSY 111.) and (PSY 233 or PSY 234)"
    assert hss.list_date == date(2026, 12, 20)  # the day the two pages were cut out


def test_ingest_replaces_the_list(hss, tmp_path):
    path = tmp_path / "b.sqlite"
    conn = connect(path)
    old = hss.model_copy(update={"courses": [hss.courses[0].model_copy(update={"code": "OLD101"})]})
    replace_hss_list(conn, old)
    conn.close()
    assert cli.main(["--db", str(path), "hss", "--pdf", str(PDF)]) == 0
    conn = connect(path)
    stored = hss_courses(conn)
    conn.close()
    assert "OLD101" not in stored and stored["AE221"]["list_date"] == "2026-12-20"
