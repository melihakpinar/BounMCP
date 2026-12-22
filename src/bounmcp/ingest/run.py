"""Ingest flows: schedule (+ quotas, prerequisites) from the ASP pages, catalog from the JSON backend."""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import httpx

from bounmcp import db
from bounmcp.ingest.http import RegClient, prereq_params, quota_params, sch_params
from bounmcp.ingest.parse_departments import parse_departments
from bounmcp.ingest.parse_finals import FinalsLayoutError, parse_finals
from bounmcp.ingest.parse_prereq import parse_prerequisites
from bounmcp.ingest.parse_quota import parse_quota
from bounmcp.ingest.parse_schedule import ScheduleFallback, parse_schedule
from bounmcp.models import CatalogCourse, Section, normalize_code, split_course_code

Log = Callable[[str], None]
_TERM = re.compile(r"^\d{4}/\d{4}-[123]$")


@dataclass
class IngestStats:
    departments: int = 0
    sections: int = 0
    quotas: int = 0
    prereqs: int = 0
    warnings: int = 0
    fallbacks: int = 0
    errors: int = 0


def _term_key(term: str) -> str:
    return term.replace("/", "-")


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", db.tr_fold(name)).strip("-")


# Deliberately broad: ValueError covers LayoutError and pydantic's ValidationError, so one malformed
# page (or a parser bug on it) is logged and the crawl goes on instead of losing the whole run.
# Blocked and Transient are not listed and still abort.
_PAGE_ERRORS = (ValueError, httpx.HTTPStatusError)


def run_schedule_ingest(
    client: RegClient,
    conn: sqlite3.Connection,
    term: str,
    short_name_filter: set[str] | None,
    *,
    with_quotas: bool,
    with_prereqs: bool,
    log: Log = print,
) -> IngestStats:
    if not _TERM.match(term):
        raise ValueError(f"term must look like YYYY/YYYY-N (e.g. 2026/2027-1), got {term!r}")
    stats = IngestStats()
    deps = parse_departments(client.get_asp("/scripts/ectsdepsel.asp", {}, key="ectsdepsel"))
    db.upsert_departments(conn, term, deps)
    stats.departments = len(deps)

    seen_codes: set[str] = set()
    by_short_name: dict[str, list[str]] = {}
    for dep in deps:
        if short_name_filter and dep.short_name not in short_name_filter:
            continue
        by_short_name.setdefault(dep.short_name, []).append(dep.name)

    for short_name, names in by_short_name.items():
        # Several programs share one short_name (SWE, TRM, LL, ...). sch.asp keys on the pair, so
        # every page is fetched and merged before the department is replaced once.
        merged: dict[tuple[str, str], Section] = {}
        for name in names:
            key = f"{_term_key(term)}/sch_{short_name}_{_slug(name)}"
            try:
                text = client.get_asp("/scripts/sch.asp", sch_params(term, short_name, name), key=key)
                page = parse_schedule(text, expected_term=term, expected_short_name=short_name)
            except ScheduleFallback as e:
                stats.fallbacks += 1
                log(f"[fallback] {short_name} / {name}: {e}")
                continue
            except _PAGE_ERRORS as e:
                stats.errors += 1
                log(f"[error] {short_name} / {name}: {e}")
                continue
            if not page:
                log(f"[empty] {short_name} / {name}")
                continue
            for s in page:
                merged.setdefault((s.code, s.section), s)
            log(f"[sch] {short_name} / {name}: {len(page)} sections")
        sections = list(merged.values())
        if not sections:
            continue
        db.replace_sections(conn, term, short_name, sections)
        stats.sections += len(sections)
        stats.warnings += sum(len(s.warnings) for s in sections)

        if with_quotas:
            scraped_at = datetime.now(UTC).isoformat(timespec="seconds")
            for s in sections:
                try:
                    abbr, num = split_course_code(s.code)
                    qtext = client.get_asp(
                        "/scripts/quotasearch.asp",
                        quota_params(abbr, num, s.section, term),
                        key=f"{_term_key(term)}/quota_{s.code}_{s.section}",
                    )
                    db.insert_quota(conn, parse_quota(qtext, code=s.code, section=s.section, term=term), scraped_at)
                    stats.quotas += 1
                except _PAGE_ERRORS as e:
                    stats.errors += 1
                    log(f"[error] quota {s.code}.{s.section}: {e}")

        if with_prereqs:
            for s in sections:
                if s.code in seen_codes:
                    continue
                seen_codes.add(s.code)
                try:
                    abbr, num = split_course_code(s.code)
                    ptext = client.get_asp(
                        "/scripts/prerequisitecheck.asp", prereq_params(abbr, num), key=f"prereq/{s.code}"
                    )
                    db.replace_prerequisites(conn, parse_prerequisites(ptext, code=s.code))
                    stats.prereqs += 1
                except _PAGE_ERRORS as e:
                    stats.errors += 1
                    log(f"[error] prereq {s.code}: {e}")
    return stats


def run_exam_ingest(client: RegClient, conn: sqlite3.Connection, log: Log = print) -> dict[str, int]:
    """Final and excuse exam schedules of the current term (the site publishes no other term).

    Run it after a schedule ingest: whichever page was read last decides the exam dates of the sections."""
    counts = {}
    for kind, params in (("final", {}), ("excuse", {"p": "ex"})):
        text = client.get_asp(
            "/buis/General/CourseFinalProgram.aspx", params, key=f"exams/{kind}", encoding="utf-8"
        )
        try:
            term, rows = parse_finals(text)
            if kind == "final" and not rows:
                raise FinalsLayoutError("no exam rows")
        except FinalsLayoutError as e:
            log(f"[error] exams {kind}: {e}; the stored schedule is kept")
            continue
        db.replace_exams(conn, term, kind, rows)
        counts[kind] = len(rows)
        log(f"[exams] {term} {kind}: {len(rows)} rows")
        if kind == "final":
            counts["moved"] = db.sync_exam_dates(conn, term)
    return counts


def _catalog_item(item: dict[str, Any]) -> CatalogCourse:
    return CatalogCourse(
        code=normalize_code(item["ders"]),
        name=item["ad"],
        name_tr=item.get("adTurkce"),
        credits=item.get("kredi"),
        ects=item.get("ects"),
        tul=item.get("tul") or None,
        bolum_kod=item.get("bolumKod"),
        syllabus_id=item.get("syllabusId"),
    )


def run_catalog_ingest(
    client: RegClient,
    conn: sqlite3.Connection,
    bolum_kod: int | None,
    page_size: int = 100,
    log: Log = print,
) -> int:
    page, total = 1, 0
    while True:
        params = {"page": str(page), "pageSize": str(page_size)}
        if bolum_kod is not None:
            params["bolumKod"] = str(bolum_kod)
        data = client.get_json("/backend/api/dersler", params, key=f"catalog/dersler_p{page}")
        if not data:
            break
        courses = [_catalog_item(i) for i in data.get("items", [])]
        db.upsert_catalog(conn, courses)
        total += len(courses)
        log(f"[catalog] page {page}/{data.get('totalPages')}: {len(courses)} courses")
        if page >= int(data.get("totalPages") or 0):
            break
        page += 1
    return total
