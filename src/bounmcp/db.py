"""SQLite storage: schema, loaders used by ingest, and read queries used by the MCP tools."""

from __future__ import annotations

import json
import re
import sqlite3
import unicodedata
from importlib import resources
from pathlib import Path
from typing import Any

from bounmcp.models import CODE_PREFIX, CatalogCourse, Department, ExamRow, HssList, Prerequisites, Quota, Section

_TR_CASEFOLD = str.maketrans({"I": "ı", "İ": "i"})


def tr_fold(s: str) -> str:
    """Turkish-aware fold: 'İNCİ MELİHA BAYTAŞ' -> 'inci meliha baytas', 'Işık' -> 'isik'."""
    s = s.translate(_TR_CASEFOLD).lower()
    s = unicodedata.normalize("NFKD", s)
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    return s.replace("ı", "i")


def connect(path: str | Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    options = {r[0] for r in conn.execute("PRAGMA compile_options")}
    if "ENABLE_FTS5" not in options:
        raise RuntimeError("this SQLite build lacks FTS5; bounmcp needs it for search")
    if str(path) != ":memory:":
        conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.executescript(resources.files("bounmcp").joinpath("schema.sql").read_text("utf-8"))
    if not conn.execute("SELECT 1 FROM catalog_fts LIMIT 1").fetchone():
        _index_catalog(conn)  # databases filled before the index existed
    return conn


def _index_catalog(conn: sqlite3.Connection) -> None:
    rows = conn.execute("SELECT code, name, name_tr FROM catalog_course").fetchall()
    if not rows:
        return
    with conn:
        conn.execute("DELETE FROM catalog_fts")
        conn.executemany(
            "INSERT INTO catalog_fts(code, name_norm, name_tr_norm) VALUES (?,?,?)",
            [(r["code"], tr_fold(r["name"]), tr_fold(r["name_tr"] or "")) for r in rows],
        )


def _term_parts(term: str) -> tuple[int, int]:
    years, season = term.split("-")
    return int(years.split("/")[0]), int(season)


def _ensure_term(conn: sqlite3.Connection, term: str) -> None:
    year, season = _term_parts(term)
    conn.execute(
        "INSERT OR IGNORE INTO term(term, year, season) VALUES (?, ?, ?)", (term, year, season)
    )


# ---------------------------------------------------------------- writers


def upsert_departments(conn: sqlite3.Connection, term: str, deps: list[Department]) -> None:
    _ensure_term(conn, term)
    conn.executemany(
        "INSERT OR IGNORE INTO department(term, short_name, name) VALUES (?, ?, ?)",
        [(term, d.short_name, d.name) for d in deps],
    )
    conn.commit()


def replace_sections(
    conn: sqlite3.Connection, term: str, short_name: str, sections: list[Section]
) -> None:
    _ensure_term(conn, term)
    with conn:
        conn.execute("DELETE FROM section WHERE term = ? AND short_name = ?", (term, short_name))
        for s in sections:
            # A section is identified by (term, code, section); if another department's page
            # listed it earlier, the row moves to this department instead of violating UNIQUE.
            conn.execute(
                "DELETE FROM section WHERE term = ? AND code = ? AND section = ?", (term, s.code, s.section)
            )
            cur = conn.execute(
                """INSERT INTO section(term, short_name, code, section, name, name_norm, credits, ects,
                                       instructor, instr_norm, exam_date, exam_slot,
                                       required_for, departments, warnings)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    term, short_name, s.code, s.section, s.name, tr_fold(s.name), s.credits, s.ects,
                    s.instructor, tr_fold(s.instructor),
                    s.exam_date.isoformat() if s.exam_date else None, s.exam_slot,
                    json.dumps(s.required_for), json.dumps(s.departments), json.dumps(s.warnings),
                ),
            )
            conn.executemany(
                "INSERT INTO meeting(section_id, kind, idx, day, slot, room) VALUES (?,?,?,?,?,?)",
                [(cur.lastrowid, m.kind, m.idx, m.day, m.slot, m.room) for m in s.meetings],
            )


def insert_quota(conn: sqlite3.Connection, q: Quota, scraped_at: str) -> None:
    with conn:
        conn.execute(
            """INSERT INTO quota_snapshot(term, code, section, capacity, open_only_for, not_open_for,
                                          rows_json, found, scraped_at)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (
                q.term, q.code, q.section, q.capacity, json.dumps(q.open_only_for),
                json.dumps(q.not_open_for), json.dumps([r.model_dump() for r in q.rows]),
                int(q.found), scraped_at,
            ),
        )


def replace_prerequisites(conn: sqlite3.Connection, p: Prerequisites) -> None:
    with conn:
        conn.execute(
            """INSERT OR REPLACE INTO prerequisite(code, groups_json, alternatives_json,
                                                   conditions_json, coreqs_json, found)
               VALUES (?,?,?,?,?,?)""",
            (
                p.code, json.dumps(p.groups), json.dumps(p.alternatives),
                json.dumps(p.conditions.model_dump()) if p.conditions else None,
                json.dumps(p.corequisites), int(p.found),
            ),
        )


def upsert_catalog(conn: sqlite3.Connection, courses: list[CatalogCourse]) -> None:
    with conn:
        conn.executemany(
            """INSERT INTO catalog_course(code, name, name_tr, credits, ects, tul, bolum_kod, syllabus_id)
               VALUES (?,?,?,?,?,?,?,?)
               ON CONFLICT(code) DO UPDATE SET name=excluded.name, name_tr=excluded.name_tr,
                    credits=excluded.credits, ects=excluded.ects, tul=excluded.tul,
                    bolum_kod=excluded.bolum_kod, syllabus_id=excluded.syllabus_id""",
            [
                (c.code, c.name, c.name_tr, c.credits, c.ects, c.tul, c.bolum_kod, c.syllabus_id)
                for c in courses
            ],
        )
        conn.executemany("DELETE FROM catalog_fts WHERE code = ?", [(c.code,) for c in courses])
        conn.executemany(
            "INSERT INTO catalog_fts(code, name_norm, name_tr_norm) VALUES (?,?,?)",
            [(c.code, tr_fold(c.name), tr_fold(c.name_tr or "")) for c in courses],
        )


def replace_exams(conn: sqlite3.Connection, term: str, kind: str, rows: list[ExamRow]) -> None:
    with conn:
        conn.execute("DELETE FROM exam WHERE term = ? AND kind = ?", (term, kind))
        conn.executemany(
            "INSERT INTO exam(term, kind, code, date, slot, time, instructor, enrolled, room) VALUES (?,?,?,?,?,?,?,?,?)",
            [(term, kind, r.code, r.date.isoformat(), r.slot, r.time, r.instructor, r.enrolled, r.room) for r in rows],
        )


def replace_hss_list(conn: sqlite3.Connection, hss: HssList) -> None:
    list_date = hss.list_date.isoformat() if hss.list_date else None
    with conn:
        conn.execute("DELETE FROM hss_course")
        conn.executemany(
            """INSERT INTO hss_course(code, name, department, credits, ects, prereq_note,
                                      description, source, list_date)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            [
                (c.code, c.name, c.department, c.credits, c.ects, c.prereq_note, c.description,
                 hss.source, list_date)
                for c in hss.courses
            ],
        )


# ---------------------------------------------------------------- readers


def hss_courses(conn: sqlite3.Connection) -> dict[str, dict[str, Any]]:
    """The ingested HSS list by course code; empty when it has not been ingested."""
    return {r["code"]: dict(r) for r in conn.execute("SELECT * FROM hss_course")}


def offered_codes(conn: sqlite3.Connection, term: str) -> set[str]:
    return {r["code"] for r in conn.execute("SELECT DISTINCT code FROM section WHERE term = ?", (term,))}


def department_names(conn: sqlite3.Connection, short_name: str) -> set[str]:
    """Every program name that uses a course prefix, over all terms ('CMPE' -> {'COMPUTER ENGINEERING'})."""
    rows = conn.execute("SELECT DISTINCT name FROM department WHERE short_name = ?", (short_name,))
    return {r["name"] for r in rows}


def term_list(conn: sqlite3.Connection) -> list[str]:
    """Ingested terms that have sections, oldest first."""
    rows = conn.execute(
        "SELECT term FROM term WHERE term IN (SELECT DISTINCT term FROM section) ORDER BY year, season"
    )
    return [r["term"] for r in rows]


def exams(conn: sqlite3.Connection, term: str, kind: str, code: str | None = None) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM exam WHERE term = ? AND kind = ? AND (? IS NULL OR code = ?) ORDER BY date, slot, code, instructor",
        (term, kind, code, code),
    )
    return [dict(r) for r in rows]


def final_slot_time(conn: sqlite3.Connection, term: str, date: str, slot: int) -> str | None:
    row = conn.execute(
        "SELECT time FROM exam WHERE term = ? AND kind = 'final' AND date = ? AND slot = ? LIMIT 1", (term, date, slot)
    ).fetchone()
    return row["time"] if row else None


def has_surname(instructor: str, surname: str) -> bool:
    """Whether the exam page's surname is a whole word (or words) of the full name: 'AK' is not in 'AKPINAR'."""
    folded = tr_fold(surname).strip()
    return bool(folded) and f" {folded} " in f" {tr_fold(instructor)} "


def sync_exam_dates(conn: sqlite3.Connection, term: str) -> int:
    """Move section exam dates to the published final schedule where it names another date or slot.

    The schedule page and the exam page are read at different times, and exams are moved. Lines are
    matched by course and instructor surname; a section is only changed when its lines agree."""
    published: dict[str, list[sqlite3.Row]] = {}
    for e in conn.execute("SELECT code, date, slot, instructor FROM exam WHERE term = ? AND kind = 'final'", (term,)):
        published.setdefault(e["code"], []).append(e)
    changes = []
    for s in conn.execute("SELECT id, code, instructor, exam_date, exam_slot FROM section WHERE term = ?", (term,)):
        when = {(e["date"], e["slot"]) for e in published.get(s["code"], []) if has_surname(s["instructor"], e["instructor"])}
        if len(when) == 1 and (s["exam_date"], s["exam_slot"]) not in when:
            changes.append((*when.pop(), s["id"]))
    with conn:
        conn.executemany("UPDATE section SET exam_date = ?, exam_slot = ? WHERE id = ?", changes)
    return len(changes)


def instructor_sections(conn: sqlite3.Connection, name: str) -> list[dict[str, Any]]:
    """Sections over all terms whose instructor name has every word of `name`, oldest first."""
    words = [w for w in tr_fold(name).split() if w]
    if not words:
        return []
    rows = conn.execute(
        "SELECT s.term, s.code, s.section, s.name, s.instructor, s.instr_norm FROM section s JOIN term t ON t.term = s.term "
        f"WHERE {' AND '.join(['instr(s.instr_norm, ?) > 0'] * len(words))} ORDER BY t.year, t.season, s.code, s.section",
        words,
    )
    return [dict(r) for r in rows if all(any(p.startswith(w) for p in r["instr_norm"].split()) for w in words)]


def room_meetings(conn: sqlite3.Connection, term: str) -> list[dict[str, Any]]:
    """Every class hour with its room; a cell that names several rooms ('ET B513,ET B513') gives one row per room."""
    rows = conn.execute(
        """SELECT m.room, m.day, m.slot, m.kind, s.code, s.section, s.name, s.instructor
           FROM meeting m JOIN section s ON s.id = m.section_id
           WHERE s.term = ? AND m.room != ''""",
        (term,),
    )
    return [{**r, "room": room} for r in rows for room in dict.fromkeys(p.strip() for p in r["room"].split(","))]


def ects_catalog(conn: sqlite3.Connection, prefix: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT code, name, name_tr, credits, ects, tul FROM catalog_course "
        "WHERE code GLOB ? AND length(code) = ? ORDER BY code",
        (f"{prefix}*", len(prefix) + 3),
    )
    return [dict(r) for r in rows]


def course_facts(conn: sqlite3.Connection, code: str) -> dict[str, Any]:
    """Credits and weekly hour split from the catalog, else the credits of the latest section."""
    row = conn.execute("SELECT credits, tul FROM catalog_course WHERE code = ?", (code,)).fetchone()
    if row is None or row["credits"] is None:
        row = conn.execute(
            "SELECT credits, NULL AS tul FROM section WHERE code = ? ORDER BY term DESC LIMIT 1", (code,)
        ).fetchone()
    return dict(row) if row else {"credits": None, "tul": None}


def latest_term(conn: sqlite3.Connection) -> str | None:
    row = conn.execute(
        "SELECT term FROM term WHERE term IN (SELECT DISTINCT term FROM section) "
        "ORDER BY year DESC, season DESC LIMIT 1"
    ).fetchone()
    return row["term"] if row else None


def list_departments(conn: sqlite3.Connection, term: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT short_name, name FROM department WHERE term = ? ORDER BY name", (term,)
    ).fetchall()
    return [dict(r) for r in rows]


def _fts_query(q: str) -> str:
    tokens = [t for t in tr_fold(q).replace('"', " ").split() if t]
    return " ".join(f'"{t}"*' for t in tokens)


# COURSE_CODE with a possibly incomplete number, so 'CMPE 25' is a prefix search
_CODE_LIKE = re.compile(rf"^{CODE_PREFIX}\s*[A-Z0-9]{{2,3}}$")


def search_sections(
    conn: sqlite3.Connection, q: str, term: str, short_name: str | None, limit: int
) -> list[dict[str, Any]]:
    """Sections whose code, English name or instructor match, then sections whose catalog name
    (English or Turkish) matches."""
    hits = _search_section_index(conn, q, term, short_name, limit)
    if len(hits) < limit:
        seen = {(h["code"], h["section"]) for h in hits}
        extra = _search_catalog_index(conn, q, term, short_name, limit + len(hits))
        hits += [h for h in extra if (h["code"], h["section"]) not in seen]
    return hits[:limit]


def _search_catalog_index(
    conn: sqlite3.Connection, q: str, term: str, short_name: str | None, limit: int
) -> list[dict[str, Any]]:
    match = _fts_query(q)
    if not match:
        return []
    rows = conn.execute(
        """SELECT s.code, s.section, s.name, s.instructor, s.credits, s.ects, s.term, s.short_name
           FROM catalog_fts f JOIN section s ON s.code = f.code
           WHERE catalog_fts MATCH ? AND s.term = ? AND (? IS NULL OR s.short_name = ?)
           ORDER BY bm25(catalog_fts), s.code, s.section LIMIT ?""",
        (match, term, short_name, short_name, limit),
    )
    return [dict(r) for r in rows]


def _search_section_index(
    conn: sqlite3.Connection, q: str, term: str, short_name: str | None, limit: int
) -> list[dict[str, Any]]:
    compact = re.sub(r"\s+", "", q).upper()
    if _CODE_LIKE.match(q.strip().upper()):
        # 'cmpe 250' / 'CMPE 25' -> prefix match on the single code token
        q = compact
    match = _fts_query(q)
    if not match:
        return []
    sql = """SELECT s.code, s.section, s.name, s.instructor, s.credits, s.ects, s.term, s.short_name
             FROM section_fts f JOIN section s ON s.id = f.rowid
             WHERE section_fts MATCH ? AND s.term = ?"""
    params: list[Any] = [match, term]
    if short_name:
        sql += " AND s.short_name = ?"
        params.append(short_name)
    sql += " ORDER BY bm25(section_fts, 5.0, 2.0, 1.0), s.code, s.section LIMIT ?"
    params.append(limit)
    return [dict(r) for r in conn.execute(sql, params).fetchall()]


def get_sections(conn: sqlite3.Connection, code: str, term: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM section WHERE code = ? AND term = ? ORDER BY section", (code, term)
    ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        for key in ("required_for", "departments", "warnings"):
            d[key] = json.loads(d[key])
        d.pop("name_norm", None)
        d.pop("instr_norm", None)
        d["meetings"] = [
            dict(m)
            for m in conn.execute(
                "SELECT kind, idx, day, slot, room FROM meeting WHERE section_id = ? ORDER BY rowid",
                (r["id"],),
            ).fetchall()
        ]
        out.append(d)
    return out


def get_catalog_course(conn: sqlite3.Connection, code: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM catalog_course WHERE code = ?", (code,)).fetchone()
    return dict(row) if row else None


def get_prerequisites(conn: sqlite3.Connection, code: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM prerequisite WHERE code = ?", (code,)).fetchone()
    if row is None:
        return None
    return {
        "code": row["code"],
        "groups": json.loads(row["groups_json"]),
        "alternatives": json.loads(row["alternatives_json"]),
        "conditions": json.loads(row["conditions_json"]) if row["conditions_json"] else None,
        "corequisites": json.loads(row["coreqs_json"]),
        "found": bool(row["found"]),
    }


def get_quota(
    conn: sqlite3.Connection, code: str, section: str, term: str
) -> dict[str, Any] | None:
    row = conn.execute(
        """SELECT * FROM quota_snapshot WHERE code = ? AND section = ? AND term = ?
           ORDER BY scraped_at DESC LIMIT 1""",
        (code, section, term),
    ).fetchone()
    if row is None:
        return None
    return {
        "code": row["code"],
        "section": row["section"],
        "term": row["term"],
        "capacity": row["capacity"],
        "open_only_for": json.loads(row["open_only_for"]),
        "not_open_for": json.loads(row["not_open_for"]),
        "rows": json.loads(row["rows_json"]),
        "found": bool(row["found"]),
        "scraped_at": row["scraped_at"],
    }


def offering_history(conn: sqlite3.Connection, code: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        """SELECT s.term, COUNT(*) AS sections, json_group_array(DISTINCT s.instructor) AS instructors
           FROM section s JOIN term t ON t.term = s.term
           WHERE s.code = ? GROUP BY s.term ORDER BY t.year, t.season""",
        (code,),
    ).fetchall()
    return [
        {
            "term": r["term"],
            "sections": r["sections"],
            "instructors": sorted(set(json.loads(r["instructors"]))),
        }
        for r in rows
    ]
