import pytest

from bounmcp.curriculum import CourseFacts, load_curricula, place_courses, pool_accepts

HSS = {"HIST105", "PHIL131", "PSY101", "EC101"}
FACTS = {
    "BIO333": CourseFacts(credits=3, tul="1+0+4"),
    "BIO101": CourseFacts(credits=4, tul="4+0+0"),
    "CHEM480": CourseFacts(credits=2, tul="2+0+0"),
}


def facts(code):
    return FACTS.get(code, CourseFacts())


@pytest.fixture(params=["2025", "pre-2025"])
def any_cur(request):
    return load_curricula()[("CMPE", request.param)]


@pytest.fixture
def old():
    return load_curricula()[("CMPE", "pre-2025")]


@pytest.fixture
def new():
    return load_curricula()[("CMPE", "2025")]


def slots_of(cur, placement):
    slots = cur.slots()
    return {course: [slots[i][1].code or slots[i][1].pool for i, c in placement.filled.items() if c == course]
            for course in placement.filled.values()}


def test_curricula_are_consistent(any_cur):
    assert [s.number for s in any_cur.semesters] == list(range(1, 9))
    pools = {s.pool for _, s in any_cur.slots() if s.pool}
    assert pools <= set(any_cur.pools)
    assert sum(s.pool == "HSS" for _, s in any_cur.slots()) == 2
    assert all(p in any_cur.pools for pool in any_cur.pools.values() for p in pool.any_of)


def test_pool_patterns_and_exclusions(new):
    def ok(pool, code):
        return pool_accepts(new, pool, code, HSS, facts)

    assert ok("CMPE", "CMPE48A") and ok("CMPE", "CMPE540")
    assert not ok("CMPE", "CMPE443") and not ok("CMPE", "CMPE350") and not ok("CMPE", "CMPE400")
    assert ok("CC", "EE313") and not ok("CC", "EE310") and ok("CC", "EE484")
    assert ok("HSS", "HIST105") and not ok("HSS", "CMPE480")
    assert ok("XSPX", "HIST105") and ok("XSPX", "BIO101") and not ok("XSPX", "CMPE350")


def test_science_pool_rejects_laboratories_and_low_credit(new):
    assert pool_accepts(new, "XSCI", "BIO101", HSS, facts)
    assert not pool_accepts(new, "XSCI", "BIO333", HSS, facts)
    assert not pool_accepts(new, "XSCI", "CHEM480", HSS, facts)
    assert not pool_accepts(new, "XSCI", "MATH401", HSS, facts)


def test_replacement_course_covers_both_slots(old):
    p = place_courses(old, ["CMPE354", "CMPE101"], HSS, facts)
    assert slots_of(old, p) == {"CMPE354": ["CMPE352", "CMPE451"], "CMPE101": ["CMPE150"]}


def test_required_course_is_not_an_hss_elective(new):
    p = place_courses(new, ["EC101"], HSS, facts)  # EC101 is on the HSS list as well
    assert slots_of(new, p) == {"EC101": ["EC101"]}


def test_matching_moves_a_flexible_course_to_make_room(old):
    # PHIL131 fits HSS and CC. With three pure HSS/CC competitors every course must still be placed.
    taken = ["PHIL131", "HIST105", "PSY101"]
    p = place_courses(old, taken, HSS, facts)
    assert p.unplaced == []
    assert slots_of(old, p)["PHIL131"] == ["CC"]


def test_only_one_management_pool_course_counts(old):
    p = place_courses(old, ["AD432", "EC331", "CMPE480"], HSS, facts)
    placed = slots_of(old, p)
    assert len({"AD432", "EC331"} & set(placed)) == 1 and len(p.unplaced) == 1
    assert "CMPE480" in placed


def test_pre_2025_needs_three_cmpe_electives(old):
    p = place_courses(old, ["IE313", "IE314", "IE413", "IE414"], HSS, facts)
    assert len(p.filled) == 3 and len(p.unplaced) == 1  # the other three slots are CMPE only


def test_unknown_and_extra_courses_are_reported(new):
    p = place_courses(new, ["HIST105", "PSY101", "PHIL131", "HIST105", "ZZZ101"], HSS, facts)
    assert p.unplaced == ["ZZZ101"]
