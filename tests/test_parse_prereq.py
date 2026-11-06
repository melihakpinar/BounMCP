from bounmcp.ingest.parse_prereq import parse_prerequisites
from bounmcp.models import PrereqCondition

from .conftest import fixture_text


def test_two_rows_math202():
    p = parse_prerequisites(fixture_text("prereq_math202.html"), code="MATH202")
    assert p.found
    assert p.and_groups == [["MATH101", "MATH131"], ["MATH201", "MATH221"]]
    assert p.alternatives == [] and p.conditions is None and p.corequisites == []


def test_padded_code_ee212():
    p = parse_prerequisites(fixture_text("prereq_ee212.html"), code="EE212")
    assert p.and_groups == [["EE210"]]


def test_alternatives_phys201():
    p = parse_prerequisites(fixture_text("prereq_PHYS201.html"), code="PHYS201")
    assert p.alternatives == [["PHYS101", "PHYS121"]] and p.and_groups == []


def test_conditions_math338():
    p = parse_prerequisites(fixture_text("prereq_MATH338.html"), code="MATH338")
    assert p.found
    assert p.conditions == PrereqCondition(
        gpa_limit=0, senior=False, junior=False, consent_and=False, consent_or=False
    )
    assert p.and_groups == [["MATH132"]]


def test_not_found_is_not_nonexistent():
    p = parse_prerequisites(fixture_text("prereq_cmpe492.html"), code="CMPE492")
    assert p.found is False and p.and_groups == [] and p.conditions is None
