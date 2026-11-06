"""Ingest flows: schedule (+ quotas, prerequisites) from the ASP pages, catalog from the JSON backend."""

from __future__ import annotations

import re
import sqlite3
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import httpx

from bounmcp import db
from bounmcp.ingest.http import RegClient, prereq_params, quota_params, sch_params, split_course_code
from bounmcp.ingest.parse_departments import parse_departments
from bounmcp.ingest.parse_prereq import parse_prerequisites
from bounmcp.ingest.parse_quota import parse_quota
from bounmcp.ingest.parse_schedule import LayoutError, ScheduleFallback, parse_schedule
from bounmcp.models import CatalogCourse, Section, normalize_code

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
    folded = unicodedata.normalize("NFKD", name.translate(str.maketrans({"I": "i", "İ": "i"})).lower())
    folded = "".join(ch for ch in folded if not unicodedata.combining(ch))
    return re.sub(r"[^a-z0-9]+", "-", folded).strip("-")


_PAGE_ERRORS = (LayoutError, ValueError, httpx.HTTPStatusError)


def run_schedule_ingest(
    client: RegClient,
    conn: sqlite3.Connection,
    term: str,
    kisaadi_filter: set[str] | None,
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
    by_kisaadi: dict[str, list[tuple[str, str]]] = {}
    for dep in deps:
        if kisaadi_filter and dep.kisaadi not in kisaadi_filter:
            continue
        by_kisaadi.setdefault(dep.kisaadi, []).append((dep.kisaadi, dep.name))

    for kisaadi, pairs in by_kisaadi.items():
        # Several programs share one kisaadi (SWE, TRM, LL, ...). sch.asp keys on the pair, so
        # every page is fetched and merged before the department is replaced once.
        merged: dict[tuple[str, str], Section] = {}
        for _, name in pairs:
            key = f"{_term_key(term)}/sch_{kisaadi}_{_slug(name)}"
            try:
                text = client.get_asp("/scripts/sch.asp", sch_params(term, kisaadi, name), key=key)
                page = parse_schedule(text, expected_term=term, expected_kisaadi=kisaadi)
            except ScheduleFallback as e:
                stats.fallbacks += 1
                log(f"[fallback] {kisaadi} / {name}: {e}")
                continue
            except _PAGE_ERRORS as e:
                stats.errors += 1
                log(f"[error] {kisaadi} / {name}: {e}")
                continue
            if not page:
                log(f"[empty] {kisaadi} / {name}")
                continue
            for s in page:
                merged.setdefault((s.code, s.section), s)
            log(f"[sch] {kisaadi} / {name}: {len(page)} sections")
        sections = list(merged.values())
        if not sections:
            continue
        db.replace_sections(conn, term, kisaadi, sections)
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
