"""Department curricula (packaged JSON) and the matching of passed courses to curriculum slots."""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass, field
from functools import cache
from importlib import resources

from pydantic import BaseModel


class CourseFacts(BaseModel):
    """What the pool rules need to know about a course; None when the catalog does not say."""

    credits: float | None = None
    tul: str | None = None  # weekly 'theory+practice+lab' hours

    @property
    def is_laboratory(self) -> bool:
        """More laboratory than lecture hours, e.g. '1+0+4' but not '3+1+3'."""
        m = re.fullmatch(r"(\d+)\+\d+\+(\d+)", self.tul or "")
        return bool(m) and int(m.group(2)) > int(m.group(1))


FactsOf = Callable[[str], CourseFacts]

# Slots are filled in this order so a course lands in the narrowest pool that still needs it.
_POOL_ORDER = ("TKF", "CMPE", "CC_CMPE", "XSCI", "HSS", "CC", "XSPX")


class Slot(BaseModel):
    """One line of a curriculum: a fixed course (``code``), an elective (``pool``), or a fixed
    course that a pool may replace (both set, e.g. PHYS202 or a science elective)."""

    code: str | None
    pool: str | None
    title: str
    credits: str
    ects: str
    prerequisites: list[str] = []
    accepts: list[str] = []  # courses that officially replace `code`
    note: str | None = None


class Semester(BaseModel):
    number: int
    slots: list[Slot]


class Pool(BaseModel):
    title: str
    source_url: str
    note: str
    include: list[str] = []  # codes or patterns such as 'CMPE4XX', 'BIOXXX'
    exclude: list[str] = []
    credits: list[float] | None = None
    no_laboratory: bool = False
    limited: list[str] = []  # of these at most `limited_max` count
    limited_max: int = 0
    any_of: list[str] = []  # union of other pools
    hss_list: bool = False  # membership comes from the ingested HSS list


class Curriculum(BaseModel):
    department: str
    version: str
    title: str
    source_url: str
    retrieved: str
    semesters: list[Semester]
    pools: dict[str, Pool]
    notes: list[str]

    def slots(self) -> list[tuple[int, Slot]]:
        return [(sem.number, slot) for sem in self.semesters for slot in sem.slots]

    def required_codes(self) -> set[str]:
        return {c for _, s in self.slots() if s.code for c in (s.code, *s.accepts)}

    def limited_codes(self, pool_name: str) -> set[str]:
        """Courses of a pool of which only one counts."""
        pool = self.pools[pool_name]
        return set(pool.limited).union(*(self.limited_codes(p) for p in pool.any_of))


@cache
def load_curricula() -> dict[tuple[str, str], Curriculum]:
    out = {}
    for f in resources.files("bounmcp").joinpath("curricula").iterdir():
        if f.name.endswith(".json"):
            c = Curriculum.model_validate_json(f.read_text("utf-8"))
            out[(c.department, c.version)] = c
    return out


def _matches(code: str, patterns: Iterable[str]) -> bool:
    """'CMPE4XX' matches any CMPE 400-level code; trailing X's stand for one character each."""
    for p in patterns:
        stem = p.rstrip("X")
        if re.fullmatch(re.escape(stem) + r"[A-Z0-9]" * (len(p) - len(stem)), code):
            return True
    return False


def pool_accepts(
    cur: Curriculum, pool_name: str, code: str, hss: Collection[str], facts_of: FactsOf
) -> bool:
    pool = cur.pools[pool_name]
    if pool.any_of:
        return any(pool_accepts(cur, p, code, hss, facts_of) for p in pool.any_of)
    if pool.hss_list:
        return code in hss
    if code in pool.limited:
        return True
    if not _matches(code, pool.include) or code in pool.exclude:
        return False
    if pool.credits is None and not pool.no_laboratory:
        return True
    facts = facts_of(code)
    if pool.no_laboratory and facts.is_laboratory:
        return False
    return pool.credits is None or facts.credits is None or facts.credits in pool.credits


@dataclass
class Placement:
    filled: dict[int, str] = field(default_factory=dict)  # index into Curriculum.slots() -> course
    unplaced: list[str] = field(default_factory=list)


def _match_electives(
    open_slots: list[tuple[int, str]], courses: list[str], accepts: Callable[[str, str], bool]
) -> dict[int, str]:
    """Maximum bipartite matching (augmenting paths) of courses to elective slots."""
    slot_of: dict[str, int] = {}
    pool_of = dict(open_slots)

    def place(slot: int, seen: set[str]) -> bool:
        for course in courses:
            if course in seen or not accepts(pool_of[slot], course):
                continue
            seen.add(course)
            if course not in slot_of or place(slot_of[course], seen):
                slot_of[course] = slot
                return True
        return False

    for slot, _ in open_slots:
        place(slot, set())
    return {slot: course for course, slot in slot_of.items()}


def place_courses(
    cur: Curriculum, taken: Iterable[str], hss: Collection[str], facts_of: FactsOf
) -> Placement:
    """Assign passed courses to curriculum slots so that as many slots as possible are filled.

    Fixed courses come first (the course itself, then its official replacement; one replacement
    may cover several slots). The rest is a maximum matching, because a course can be eligible
    for several pools and a greedy assignment could leave a fillable slot open.
    """
    courses = list(dict.fromkeys(taken))
    slots = [s for _, s in cur.slots()]
    out = Placement()
    for i, s in enumerate(slots):
        hit = next((c for c in (s.code, *s.accepts) if c and c in courses), None)
        if hit:
            out.filled[i] = hit
    fixed = set(out.filled.values())
    # A required course never doubles as an elective, even when its pool pattern matches.
    free = [c for c in courses if c not in fixed and c not in cur.required_codes()]
    open_slots = sorted(
        ((i, s.pool) for i, s in enumerate(slots) if i not in out.filled and s.pool),
        key=lambda x: (_POOL_ORDER.index(x[1]), x[0]),
    )

    # At most `limited_max` (one) limited course may count in a pool: try each choice.
    limited = {name: p for name, p in cur.pools.items() if p.limited}
    candidates = [c for c in free if any(c in p.limited for p in limited.values())]
    best: dict[int, str] = {}
    for allowed in [*candidates, None]:
        def accepts(pool: str, code: str, allowed: str | None = allowed) -> bool:
            if pool in limited and code in limited[pool].limited and code != allowed:
                return False
            return pool_accepts(cur, pool, code, hss, facts_of)

        match = _match_electives(open_slots, free, accepts)
        if len(match) > len(best):
            best = match
    out.filled |= best
    used = set(out.filled.values())
    out.unplaced = [c for c in courses if c not in used]
    return out
