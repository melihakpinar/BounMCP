from bounmcp.ingest.parse_quota import parse_quota
from bounmcp.models import QuotaRow

from .conftest import fixture_text


def test_quota_consent():
    q = parse_quota(fixture_text("quota_cmpe362.html"), code="CMPE362", section="01", term="2026/2027-1")
    assert q.found and q.capacity == 42
    assert q.open_only_for == [] and q.not_open_for == []
    assert q.rows == [QuotaRow(department="ALL", status="ALL", quota="Consent Of Instructor", current=43)]


def test_quota_open_only_for_and_overflow():
    q = parse_quota(fixture_text("quota_ec101.html"), code="EC101", section="01", term="2026/2027-1")
    assert q.capacity == 195
    assert "ECONOMICS" in q.open_only_for and "TOURISM MANAGEMENT" in q.open_only_for
    assert "LAW PR." in q.open_only_for
    assert not any(d.startswith("and ") for d in q.open_only_for)
    r = next(r for r in q.rows if r.department == "ALL")
    assert r.quota == 150 and r.current == 257
    assert q.rows[1] == QuotaRow(
        department="GUIDANCE & PSYCHOLOGICAL COUNSELING", status="UNDERGRADUATE", quota="Unlimited", current=0
    )


def test_quota_mixed_rows():
    q = parse_quota(fixture_text("quota_cmpe150.html"), code="CMPE150", section="01", term="2026/2027-1")
    assert q.capacity == 168 and len(q.rows) == 3
    assert {r.quota for r in q.rows} == {"Consent Of Instructor", "Unlimited"}


def test_quota_not_found():
    q = parse_quota(fixture_text("quota_bad.html"), code="ZZZ999", section="01", term="2026/2027-1")
    assert q.found is False and q.rows == [] and q.capacity is None
