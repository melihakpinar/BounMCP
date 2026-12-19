CREATE TABLE IF NOT EXISTS term (
    term   TEXT PRIMARY KEY,          -- '2026/2027-1'
    year   INTEGER NOT NULL,          -- 2026
    season INTEGER NOT NULL           -- 1 fall, 2 spring, 3 summer
);

CREATE TABLE IF NOT EXISTS department (
    term    TEXT NOT NULL,
    short_name TEXT NOT NULL,
    name    TEXT NOT NULL,
    PRIMARY KEY (term, short_name, name)
);

CREATE TABLE IF NOT EXISTS section (
    id           INTEGER PRIMARY KEY,
    term         TEXT NOT NULL,
    short_name      TEXT NOT NULL,
    code         TEXT NOT NULL,       -- 'CMPE250'
    section      TEXT NOT NULL,       -- '01'
    name         TEXT NOT NULL,
    name_norm    TEXT NOT NULL,
    credits      REAL,
    ects         REAL,
    instructor   TEXT NOT NULL,
    instr_norm   TEXT NOT NULL,
    exam_date    TEXT,                -- ISO date
    exam_slot    INTEGER,
    required_for TEXT NOT NULL,       -- JSON list
    departments  TEXT NOT NULL,       -- JSON list
    warnings     TEXT NOT NULL,       -- JSON list
    -- A section exists once per term no matter which department page (short_name) listed it;
    -- db.replace_sections deletes by (term, short_name) AND by (term, code, section) before inserting.
    UNIQUE (term, code, section)
);
CREATE INDEX IF NOT EXISTS section_code_idx ON section (code, term);
CREATE INDEX IF NOT EXISTS section_term_dept_idx ON section (term, short_name);

CREATE TABLE IF NOT EXISTS meeting (
    section_id INTEGER NOT NULL REFERENCES section(id) ON DELETE CASCADE,
    kind       TEXT NOT NULL CHECK (kind IN ('LEC', 'PS', 'LAB')),
    idx        INTEGER NOT NULL,
    day        TEXT NOT NULL,
    slot       INTEGER NOT NULL,
    room       TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS meeting_section_idx ON meeting (section_id);

CREATE TABLE IF NOT EXISTS quota_snapshot (
    term          TEXT NOT NULL,
    code          TEXT NOT NULL,
    section       TEXT NOT NULL,
    capacity      INTEGER,
    open_only_for TEXT NOT NULL,      -- JSON list
    not_open_for  TEXT NOT NULL,      -- JSON list
    rows_json     TEXT NOT NULL,      -- JSON list of QuotaRow
    found         INTEGER NOT NULL,
    scraped_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS quota_key_idx ON quota_snapshot (term, code, section, scraped_at);

CREATE TABLE IF NOT EXISTS prerequisite (
    code              TEXT PRIMARY KEY,
    groups_json   TEXT NOT NULL,
    alternatives_json TEXT NOT NULL,
    conditions_json   TEXT,
    coreqs_json       TEXT NOT NULL,
    found             INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS catalog_course (
    code        TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    name_tr     TEXT,
    credits     REAL,
    ects        REAL,
    tul         TEXT,
    bolum_kod   INTEGER,
    syllabus_id INTEGER
);

-- The university's HSS elective list; every ingest replaces the whole list.
CREATE TABLE IF NOT EXISTS hss_course (
    code        TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    department  TEXT NOT NULL,
    credits     REAL,
    ects        REAL,
    prereq_note TEXT,
    description TEXT,
    source      TEXT NOT NULL,       -- file name of the PDF
    list_date   TEXT                 -- ISO creation date of the PDF
);

-- Published exam schedules; every ingest replaces the (term, kind) it covers.
CREATE TABLE IF NOT EXISTS exam (
    term       TEXT NOT NULL,
    kind       TEXT NOT NULL CHECK (kind IN ('final', 'excuse')),
    code       TEXT NOT NULL,
    date       TEXT NOT NULL,        -- ISO date
    slot       INTEGER NOT NULL,
    time       TEXT NOT NULL,        -- '09:00-12:00'; excuse exams use other hours
    instructor TEXT NOT NULL,        -- surname
    enrolled   INTEGER,
    room       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS exam_code_idx ON exam (code, term);

-- Catalog names for search: sections only carry the English name.
CREATE VIRTUAL TABLE IF NOT EXISTS catalog_fts USING fts5(
    code UNINDEXED, name_norm, name_tr_norm, tokenize="unicode61 remove_diacritics 2"
);

CREATE VIRTUAL TABLE IF NOT EXISTS section_fts USING fts5(
    code, name_norm, instr_norm,
    content='section', content_rowid='id',
    tokenize="unicode61 remove_diacritics 2"
);
CREATE TRIGGER IF NOT EXISTS section_ai AFTER INSERT ON section BEGIN
    INSERT INTO section_fts(rowid, code, name_norm, instr_norm)
    VALUES (new.id, new.code, new.name_norm, new.instr_norm);
END;
CREATE TRIGGER IF NOT EXISTS section_ad AFTER DELETE ON section BEGIN
    INSERT INTO section_fts(section_fts, rowid, code, name_norm, instr_norm)
    VALUES ('delete', old.id, old.code, old.name_norm, old.instr_norm);
END;
CREATE TRIGGER IF NOT EXISTS section_au AFTER UPDATE ON section BEGIN
    INSERT INTO section_fts(section_fts, rowid, code, name_norm, instr_norm)
    VALUES ('delete', old.id, old.code, old.name_norm, old.instr_norm);
    INSERT INTO section_fts(rowid, code, name_norm, instr_norm)
    VALUES (new.id, new.code, new.name_norm, new.instr_norm);
END;
