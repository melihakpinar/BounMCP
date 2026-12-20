"""Timetable logic without database or MCP types: LAB/PS group choice, conflict counting,
registration eligibility and the search for section combinations."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from itertools import combinations
from typing import Any, Literal

Cell = tuple[str, int]  # (day, slot)
Eligibility = Literal["open", "consent", "no quota", "unknown"]

DAYS = ("M", "T", "W", "Th", "F", "St", "Su")
MAX_CONFLICT_HOURS = 2  # what advisors normally approve


@dataclass
class Sect:
    """What the timetable search needs to know about one section."""

    ref: str  # 'CMPE250.01'
    code: str
    fixed: set[Cell]  # lectures, and LAB/PS meetings without a parallel group
    choices: list[dict[str, set[Cell]]]  # per LAB/PS kind: group label -> cells; one group is attended
    exam: tuple[str, int] | None = None
    eligibility: Eligibility = "unknown"
    row: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_row(cls, row: dict[str, Any], eligibility: Eligibility = "unknown") -> Sect:
        ref = f"{row['code']}.{row['section']}"
        kinds: dict[str, dict[str, set[Cell]]] = defaultdict(lambda: defaultdict(set))
        fixed: set[Cell] = set()
        for m in row["meetings"]:
            cell = (m["day"], m["slot"])
            if m["kind"] == "LEC":
                fixed.add(cell)
            else:
                kinds[m["kind"]][f"{ref} {m['kind']} {m['idx']}"].add(cell)
        choices = []
        for groups in kinds.values():
            if len(groups) == 1:
                fixed |= next(iter(groups.values()))
            else:
                choices.append(dict(groups))
        exam = (row["exam_date"], row["exam_slot"]) if row["exam_date"] and row["exam_slot"] else None
        return cls(ref, row["code"], fixed, choices, exam, eligibility, row)

    def without_days(self, days: Iterable[str]) -> Sect | None:
        """The section with LAB/PS groups on the given days dropped; None when it cannot avoid them."""
        days = set(days)
        if any(day in days for day, _ in self.fixed):
            return None
        choices = [{g: c for g, c in ch.items() if not any(d in days for d, _ in c)} for ch in self.choices]
        if not all(choices):
            return None
        dropped = {g for before, after in zip(self.choices, choices, strict=True) for g in before.keys() - after.keys()}
        meetings = [m for m in self.row.get("meetings", []) if f"{self.ref} {m['kind']} {m['idx']}" not in dropped]
        return Sect(self.ref, self.code, self.fixed, choices, self.exam, self.eligibility, {**self.row, "meetings": meetings})


def _mask(cells: Iterable[Cell]) -> int:
    """Cells as a bit set, 16 bits per day, so overlaps are integer operations."""
    bits = 0
    for day, slot in cells:
        bits |= 1 << (16 * DAYS.index(day) + slot)
    return bits


@dataclass
class Timetable:
    conflict_hours: int
    overlaps: int  # meetings beyond the first in each conflicting hour; 2 for a three-way clash
    groups: list[str]  # the LAB/PS group chosen for every choice
    conflicts: dict[Cell, list[str]]  # cell -> labels that meet there


def _best_groups(sections: Sequence[Sect]) -> tuple[tuple[int, int], list[str]]:
    """Pick one LAB/PS group per choice so that the fewest hours conflict (then the fewest overlaps).

    A conflict hour is a (day, slot) cell with two or more attended meetings. Branch and bound:
    adding a group never lowers the cost, so a branch that reaches the best cost is cut.
    """
    once = twice = overlaps = 0
    for s in sections:
        m = _mask(s.fixed)
        overlaps += (once & m).bit_count()
        twice |= once & m
        once |= m
    choices = sorted(
        ([(label, _mask(cells)) for label, cells in ch.items()] for s in sections for ch in s.choices), key=len
    )
    best_cost = (10**6, 0)
    best_groups: list[str] = []

    def descend(i: int, once: int, twice: int, overlaps: int, chosen: list[str]) -> None:
        nonlocal best_cost, best_groups
        cost = (twice.bit_count(), overlaps)
        if cost >= best_cost:
            return
        if i == len(choices):
            best_cost, best_groups = cost, chosen
            return
        # Groups that clash least now are tried first, so a good bound is found early.
        for label, m in sorted(choices[i], key=lambda g: (once & g[1]).bit_count()):
            hit = once & m
            descend(i + 1, once | m, twice | hit, overlaps + hit.bit_count(), [*chosen, label])

    descend(0, once, twice, overlaps, [])
    return best_cost, best_groups


def timetable_cost(sections: Sequence[Sect]) -> tuple[int, int]:
    """(conflict hours, overlaps) with the best LAB/PS groups."""
    return _best_groups(sections)[0]


def best_timetable(sections: Sequence[Sect]) -> Timetable:
    """The best LAB/PS groups for the sections and what still conflicts."""
    cost, groups = _best_groups(sections)
    chosen = set(groups)
    where: dict[Cell, list[str]] = defaultdict(list)
    for s in sections:
        for cell in s.fixed:
            where[cell].append(s.ref)
        for ch in s.choices:
            for label in chosen & ch.keys():
                for cell in ch[label]:
                    where[cell].append(label)
    conflicts = {c: sorted(who) for c, who in sorted(where.items(), key=lambda x: cell_key(x[0])) if len(who) > 1}
    return Timetable(*cost, groups, conflicts)


def cell_key(cell: Cell) -> tuple[int, int]:
    return DAYS.index(cell[0]), cell[1]


def final_clashes(sections: Iterable[Sect]) -> list[tuple[str, str, tuple[str, int]]]:
    by_exam: dict[tuple[str, int], list[str]] = defaultdict(list)
    for s in sections:
        if s.exam:
            by_exam[s.exam].append(s.ref)
    return [(a, b, exam) for exam, refs in sorted(by_exam.items()) for a, b in combinations(refs, 2)]


def fitting_groups(section: Sect, current: Sequence[Sect]) -> list[str] | None:
    """LAB/PS groups of all the sections with which `section` adds no conflict to `current`,
    or None when it cannot fit."""
    table = best_timetable([*current, section])
    if (table.conflict_hours, table.overlaps) > timetable_cost(current):
        return None
    return sorted(table.groups)


# ------------------------------------------------------------------ eligibility


def _norm(name: str) -> str:
    return re.sub(r"[\s&]+", " ", name).strip().upper()


def eligibility(quota: dict[str, Any] | None, department_names: Iterable[str], level: str = "UNDERGRADUATE") -> Eligibility:
    """Whether a quota snapshot lets an undergraduate of a department register.

    'no quota' means the page restricts the section to, or gives quotas only to, other departments.
    """
    if quota is None or not quota["found"]:
        return "unknown"
    names = {_norm(n) for n in department_names}
    if quota["open_only_for"] and not names & {_norm(d) for d in quota["open_only_for"]}:
        return "no quota"
    if names & {_norm(d) for d in quota["not_open_for"]}:
        return "no quota"
    if not quota["rows"]:
        return "unknown"
    mine = [r for r in quota["rows"] if _norm(r["department"]) in names | {"ALL"} and r["status"] in ("ALL", level) and r["quota"] != 0]
    if not mine:
        return "no quota"
    return "consent" if all(r["quota"] == "Consent Of Instructor" for r in mine) else "open"


# ------------------------------------------------------------------ section combinations


@dataclass
class Combination:
    sections: list[Sect]
    cost: tuple[int, int]  # (conflict hours, overlaps)
    clashes: list[tuple[str, str, tuple[str, int]]]

    def rank(self) -> tuple[int, int, int, int, list[str]]:
        consent = sum(s.eligibility == "consent" for s in self.sections)
        return len(self.clashes), *self.cost, consent, [s.ref for s in self.sections]


def find_combinations(
    options: dict[str, list[Sect]], keep: Sequence[Sect], max_conflicts: int, limit: int, budget: int = 20_000
) -> tuple[list[Combination], bool]:
    """Section combinations with as many of the courses as possible, best first.

    Tries all courses, then all but one, and so on, and stops at the first size with a solution.
    Every size has its own step budget, so running out on one still leaves the smaller ones to try.
    Within a size, backtracks over the sections of each course (fewest sections first) and cuts a
    branch when lectures alone exceed `max_conflicts`. Returns (combinations, search_complete).
    """
    codes = sorted(options, key=lambda c: (len(options[c]), c))
    steps = 0
    found: list[Combination] = []
    masks = {s.ref: _mask(s.fixed) for sections in options.values() for s in sections}
    base_once = base_twice = 0
    for s in keep:
        base_twice |= base_once & _mask(s.fixed)
        base_once |= _mask(s.fixed)

    def descend(subset: Sequence[str], i: int, picked: list[Sect], once: int, twice: int) -> bool:
        nonlocal steps
        steps += 1
        if steps > budget:
            return False
        if i == len(subset):
            chosen = [*keep, *picked]
            cost = timetable_cost(chosen)
            if cost[0] <= max_conflicts:
                found.append(Combination(chosen, cost, final_clashes(chosen)))
            return True
        for s in options[subset[i]]:
            m = masks[s.ref]
            clash = twice | once & m
            if clash.bit_count() > max_conflicts:
                continue
            if not descend(subset, i + 1, [*picked, s], once | m, clash):
                return False
        return True

    complete = True
    for size in range(len(codes), -1, -1):
        steps = 0
        for subset in combinations(codes, size):
            if not descend(subset, 0, [], base_once, base_twice):
                complete = False
                break
        if found:
            break
    found.sort(key=Combination.rank)
    return found[:limit], complete


# ------------------------------------------------------------------ offering pattern

Pattern = Literal["every term", "fall only", "spring only", "irregular", "unknown"]


def offering_pattern(offered: Iterable[str], ingested: Iterable[str]) -> Pattern:
    """Pattern over the last three ingested fall and spring terms; 'unknown' for a course that was never
    offered or with fewer than two of each season."""
    offered = set(offered)
    if not offered:
        return "unknown"
    terms = sorted(ingested, reverse=True)
    falls, springs = ([t for t in terms if t.endswith(f"-{season}")][:3] for season in (1, 2))
    if len(falls) < 2 or len(springs) < 2:
        return "unknown"
    fall, spring = (sum(t in offered for t in ts) / len(ts) for ts in (falls, springs))
    if fall > 0.5 and spring > 0.5:
        return "every term"
    if fall > 0.5 and spring == 0:
        return "fall only"
    if spring > 0.5 and fall == 0:
        return "spring only"
    return "irregular"
