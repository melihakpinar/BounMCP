import random
from itertools import product

import pytest

from bounmcp.schedule import Sect, best_timetable, eligibility, find_combinations, fitting_groups, offering_pattern

NAMES = {"COMPUTER ENGINEERING"}


def sect(ref, fixed, choices=(), exam=None):
    return Sect(ref, ref.split(".")[0], set(fixed), [dict(c) for c in choices], exam)


def random_sect(rng, ref):
    def cells(n):
        return {(rng.choice("MTW"), rng.randint(1, 5)) for _ in range(n)}

    choices = [
        {f"{ref} {kind} {i}": cells(2) for i in range(rng.randint(2, 3))} for kind in ("LAB", "PS")[: rng.randint(0, 2)]
    ]
    return sect(ref, cells(2), choices)


def brute_force_hours(sections):
    """Fewest conflict hours over every possible LAB/PS choice."""
    best = None
    for picked in product(*[list(c.values()) for s in sections for c in s.choices]):
        cells = [c for s in sections for c in s.fixed] + [c for g in picked for c in g]
        hours = sum(1 for c in set(cells) if cells.count(c) > 1)
        best = hours if best is None else min(best, hours)
    return best


@pytest.mark.parametrize("seed", range(40))
def test_best_timetable_matches_brute_force(seed):
    rng = random.Random(seed)
    sections = [random_sect(rng, f"C{i}.01") for i in range(3)]
    table = best_timetable(sections)
    assert table.conflict_hours == brute_force_hours(sections) == len(table.conflicts)
    assert len(table.groups) == sum(len(s.choices) for s in sections)


@pytest.mark.parametrize("seed", range(20))
def test_combinations_match_brute_force(seed):
    rng = random.Random(seed)
    options = {f"C{i}": [random_sect(rng, f"C{i}.{n:02d}") for n in range(1, 4)] for i in range(3)}
    found, complete = find_combinations(options, [], max_conflicts=1, limit=5)
    full = [brute_force_hours(p) for p in product(*options.values())]
    feasible = [h for h in full if h <= 1]
    assert complete
    if feasible:
        assert len(found[0].sections) == 3 and found[0].cost[0] == min(feasible)
    else:
        assert len(found[0].sections) < 3


def test_section_hitting_every_lab_group_does_not_fit():
    cmpe443 = sect("CMPE443.01", {("T", 3)}, [{"CMPE443.01 LAB 1": {("T", 5), ("T", 6)}, "CMPE443.01 LAB 2": {("T", 8), ("T", 9)}}])
    assert fitting_groups(sect("ED211.01", {("T", 6), ("T", 7), ("T", 8)}), [cmpe443]) is None
    assert fitting_groups(sect("X101.01", {("T", 6)}), [cmpe443]) == ["CMPE443.01 LAB 2"]


def test_lab_groups_of_two_courses_are_chosen_together():
    a = sect("A101.01", set(), [{"A101.01 LAB 1": {("T", 6)}, "A101.01 LAB 2": {("W", 6)}}])
    b = sect("B101.01", {("W", 6)}, [{"B101.01 LAB 1": {("T", 6)}, "B101.01 LAB 2": {("F", 6)}}])
    assert fitting_groups(b, [a]) == ["A101.01 LAB 1", "B101.01 LAB 2"]


def test_smaller_plans_are_tried_when_the_budget_runs_out():
    # every pair of courses clashes, so only one course fits, and the full size exhausts the budget
    options = {f"C{i}": [sect(f"C{i}.{n:02d}", {("M", 1), ("M", 2)}, ) for n in range(1, 9)] for i in range(6)}
    found, complete = find_combinations(options, [], max_conflicts=0, limit=1, budget=20)
    assert not complete and len(found[0].sections) == 1


def test_third_course_in_an_already_conflicting_hour_does_not_fit():
    current = [sect("A101.01", {("Th", 5)}), sect("B101.01", {("Th", 5)})]
    assert best_timetable(current).conflict_hours == 1
    assert fitting_groups(sect("C101.01", {("Th", 5)}), current) is None


def quota(rows=(), only=(), never=()):
    return {"found": True, "open_only_for": list(only), "not_open_for": list(never),
            "rows": [{"department": d, "status": s, "quota": q} for d, s, q in rows]}


@pytest.mark.parametrize(("q", "expected"), [
    (None, "unknown"),
    (quota(), "unknown"),
    (quota([("ALL", "ALL", 30)]), "open"),
    (quota([("ALL", "ALL", "Consent Of Instructor")]), "consent"),
    (quota([("COMPUTER ENGINEERING", "UNDERGRADUATE", "Unlimited"), ("ALL", "ALL", "Consent Of Instructor")]), "open"),
    (quota([("HISTORY", "ALL", 4)]), "no quota"),
    (quota([("COMPUTER ENGINEERING", "MASTER", 4)]), "no quota"),
    (quota([("ALL", "ALL", 0)]), "no quota"),
    (quota([("ALL", "ALL", 5)], only=["HISTORY"]), "no quota"),
    (quota([("ALL", "ALL", 5)], never=["COMPUTER  ENGINEERING"]), "no quota"),
])
def test_eligibility(q, expected):
    assert eligibility(q, NAMES) == expected


def test_offering_pattern():
    terms = [f"{y}/{y + 1}-{s}" for y in (2023, 2024, 2025) for s in (1, 2)] + ["2026/2027-1"]
    falls, springs = [t for t in terms if t.endswith("-1")], [t for t in terms if t.endswith("-2")]
    assert offering_pattern(falls, terms) == "fall only"
    assert offering_pattern(springs, terms) == "spring only"
    assert offering_pattern(terms, terms) == "every term"
    assert offering_pattern(falls[:1], terms) == "irregular"
    assert offering_pattern(["2026/2027-1"], ["2026/2027-1"]) == "unknown"
