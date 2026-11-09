from bounmcp.ingest.parse_departments import parse_departments
from bounmcp.models import Department

from .conftest import fixture_text


def test_parse_departments_pairs():
    deps = parse_departments(fixture_text("ectsdepsel.html"))
    assert len(deps) == 83
    assert len({d.short_name for d in deps}) == 73
    assert Department(short_name="CMPE", name="COMPUTER ENGINEERING") in deps
    assert sum(1 for d in deps if d.short_name == "TRM") == 3
    assert any(d.name == "TURİZM VE OTEL İŞLETMECİLİĞİ PROGRAMI" for d in deps)
