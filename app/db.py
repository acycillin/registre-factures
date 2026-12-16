"""SQLite database: one file in data/system/. Every value keeps where it came from."""
import json
import sqlite3
import threading
import datetime

from .config import DB_PATH, SYSTEM_DIR

SCHEMA = """
CREATE TABLE IF NOT EXISTS files (
    id INTEGER PRIMARY KEY,
    company TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    orig_name TEXT NOT NULL,
    stored_path TEXT NOT NULL,          -- the untouched original under Originaux/
    kind TEXT NOT NULL DEFAULT 'pdf',   -- pdf | bank_export
    received_at TEXT NOT NULL,
    page_count INTEGER,
    status TEXT NOT NULL DEFAULT 'new', -- new | sorted | error
    error TEXT,
    UNIQUE(company, sha256)
);
CREATE TABLE IF NOT EXISTS pages (
    id INTEGER PRIMARY KEY,
    file_id INTEGER NOT NULL REFERENCES files(id),
    page_no INTEGER NOT NULL,
    page_type TEXT,
    info TEXT,                          -- JSON: what the classifier read on this page
    UNIQUE(file_id, page_no)
);
CREATE TABLE IF NOT EXISTS documents (
    id INTEGER PRIMARY KEY,
    company TEXT NOT NULL,
    file_id INTEGER NOT NULL REFERENCES files(id),
    property TEXT,
    doc_type TEXT NOT NULL,             -- invoice | credit_note | tax_document | payment_confirmation | bank_statement | offer | order | service_report | contract | reminder | other
    main_pages TEXT NOT NULL,           -- JSON list of page numbers in the original
    copy_pages TEXT NOT NULL DEFAULT '[]',
    annex_pages TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'sorted', -- sorted | ok | review | confirmed | out_of_scope | duplicate | error
    supplier_id TEXT,
    fields TEXT NOT NULL DEFAULT '{}',  -- JSON: accepted values (both readers agree, or confirmed by a person)
    readings TEXT NOT NULL DEFAULT '{}',-- JSON: {reader_name: raw values}
    field_pages TEXT NOT NULL DEFAULT '{}', -- JSON: field -> page it came from
    issues TEXT NOT NULL DEFAULT '[]',  -- JSON: [{code, level: review|flag, message, field}]
    register TEXT NOT NULL DEFAULT '{}',-- JSON: register columns produced by rules + linking
    locked TEXT NOT NULL DEFAULT '[]',  -- JSON: fields confirmed by a person, never changed by the system
    confirmed_by TEXT,
    confirmed_at TEXT,
    assigned_to TEXT,
    archive_path TEXT,
    note TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS payments (
    id INTEGER PRIMARY KEY,
    company TEXT NOT NULL,
    document_id INTEGER REFERENCES documents(id),   -- the payment confirmation it was read from
    line_no INTEGER NOT NULL,
    batch TEXT,
    date TEXT,
    payee TEXT,
    supplier_id TEXT,
    amount REAL,
    reference TEXT,
    matched TEXT NOT NULL DEFAULT '[]', -- JSON: document ids this payment was matched to
    match_kind TEXT,                    -- reference | amount | none
    UNIQUE(document_id, line_no)
);
CREATE TABLE IF NOT EXISTS bank_movements (
    id INTEGER PRIMARY KEY,
    company TEXT NOT NULL,
    file_id INTEGER REFERENCES files(id),
    date TEXT,
    amount REAL,
    counterparty TEXT,
    reference TEXT,
    batch TEXT
);
CREATE TABLE IF NOT EXISTS investigations (
    id INTEGER PRIMARY KEY,
    company TEXT NOT NULL,
    key TEXT NOT NULL,                  -- stable key, so a run never creates the same point twice
    kind TEXT NOT NULL,
    title TEXT NOT NULL,
    details TEXT,
    amount REAL,
    document_id INTEGER,
    payment_id INTEGER,
    status TEXT NOT NULL DEFAULT 'Ouvert',
    answer TEXT,
    active INTEGER NOT NULL DEFAULT 1,  -- 0 when the last run no longer finds the problem
    updated_by TEXT,
    updated_at TEXT,
    created_at TEXT NOT NULL,
    UNIQUE(company, key)
);
CREATE TABLE IF NOT EXISTS users (
    name TEXT PRIMARY KEY,
    pw_hash TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'reviewer',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL,               -- running | ok | failed
    summary TEXT,
    log_path TEXT
);
CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY,
    at TEXT NOT NULL,
    user TEXT,
    action TEXT NOT NULL,
    document_id INTEGER,
    details TEXT
);
CREATE INDEX IF NOT EXISTS idx_docs_status ON documents(company, status);
CREATE INDEX IF NOT EXISTS idx_docs_file ON documents(file_id);
"""

JSON_COLS = {"matched", "main_pages", "copy_pages", "annex_pages", "fields", "readings", "field_pages", "issues",
             "register", "locked", "info", "summary", "details"}

_local = threading.local()


def now():
    return datetime.datetime.now().isoformat(timespec="seconds")


def conn():
    c = getattr(_local, "conn", None)
    if c is None:
        SYSTEM_DIR.mkdir(parents=True, exist_ok=True)
        c = sqlite3.connect(DB_PATH, timeout=30)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA foreign_keys=ON")
        c.executescript(SCHEMA)
        _local.conn = c
    return c


def row(r):
    if r is None:
        return None
    d = dict(r)
    for k in JSON_COLS & d.keys():
        if isinstance(d[k], str):
            try:
                d[k] = json.loads(d[k])
            except json.JSONDecodeError:
                pass
    return d


def q(sql, *args):
    return [row(r) for r in conn().execute(sql, args).fetchall()]


def q1(sql, *args):
    return row(conn().execute(sql, args).fetchone())


def ex(sql, *args):
    cur = conn().execute(sql, [json.dumps(a, ensure_ascii=False) if isinstance(a, (dict, list)) else a for a in args])
    conn().commit()
    return cur.lastrowid


def update(table, id_, **values):
    if not values:
        return
    cols = ", ".join(f"{k} = ?" for k in values)
    vals = [json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v for v in values.values()]
    conn().execute(f"UPDATE {table} SET {cols} WHERE id = ?", [*vals, id_])
    conn().commit()


def audit(user, action, document_id=None, details=None):
    ex("INSERT INTO audit(at, user, action, document_id, details) VALUES (?,?,?,?,?)",
       now(), user, action, document_id, details or {})
