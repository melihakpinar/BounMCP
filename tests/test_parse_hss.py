from datetime import date

import pytest

from bounmcp.db import connect, hss_courses, replace_hss_list
from bounmcp.ingest import cli
from bounmcp.ingest.parse_hss import parse_hss_pdf

from .conftest import FIXTURES

PDF = FIXTURES / "hss_list.pdf"  # pages 1 and 17 of the September 2025 list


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


def test_header_skipped_and_repeated_code_kept_once(hss):
    codes = [c.code for c in hss.courses]
    assert "CODE" not in codes and len(codes) == 12
    assert codes.count("FA485") == 1  # listed twice, the second row without credits
    assert next(c for c in hss.courses if c.code == "FA485").credits == 3.0
    assert hss.list_date == date(2025, 9, 15)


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
    assert "OLD101" not in stored and stored["AE221"]["list_date"] == "2025-09-15"
