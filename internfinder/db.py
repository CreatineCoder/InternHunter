"""SQLite schema + accessors. The DB is a sidecar: dedupe reads it, the pipeline writes to it."""
from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from pathlib import Path

from .models import JobPosting, utcnow

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    source_id TEXT NOT NULL,
    title TEXT NOT NULL,
    company TEXT NOT NULL,
    company_slug TEXT,
    company_norm TEXT,
    location TEXT,
    is_remote INTEGER NOT NULL DEFAULT 0,
    url TEXT NOT NULL,
    apply_url TEXT,
    description TEXT,
    posted_at TEXT,
    first_seen_at TEXT NOT NULL,
    stipend_text TEXT,
    eligibility_text TEXT,
    yc_batch TEXT,
    team_size INTEGER,
    applicant_count INTEGER,
    direct_ats_link INTEGER NOT NULL DEFAULT 0,
    role_family TEXT,
    score INTEGER,
    score_reasons TEXT,
    reject_reason TEXT
);
CREATE INDEX IF NOT EXISTS idx_jobs_first_seen ON jobs(first_seen_at);
CREATE INDEX IF NOT EXISTS idx_jobs_company_slug ON jobs(company_slug);

CREATE TABLE IF NOT EXISTS known_slugs (
    ats TEXT NOT NULL,
    slug TEXT NOT NULL,
    discovered_at TEXT NOT NULL,
    discovered_from TEXT,
    last_polled_at TEXT,
    poll_tier TEXT NOT NULL DEFAULT 'warm' CHECK (poll_tier IN ('hot','warm','cold')),
    consecutive_failures INTEGER NOT NULL DEFAULT 0,
    consecutive_404s INTEGER NOT NULL DEFAULT 0,
    job_count_last_run INTEGER,
    last_match_at TEXT,
    retired INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (ats, slug)
);

CREATE TABLE IF NOT EXISTS watcher_state (
    url TEXT PRIMARY KEY,
    content_hash TEXT NOT NULL,
    last_checked_at TEXT NOT NULL,
    content_text TEXT
);

CREATE TABLE IF NOT EXISTS applied (
    job_id TEXT PRIMARY KEY,
    applied_at TEXT NOT NULL,
    notes TEXT
);

CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    counts TEXT,
    errors TEXT,
    dry_run INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS gmail_processed (
    message_id TEXT PRIMARY KEY,
    processed_at TEXT NOT NULL
);
"""

JOB_COLUMNS = [
    "id", "source", "source_id", "title", "company", "company_slug", "company_norm",
    "location", "is_remote", "url", "apply_url", "description", "posted_at", "first_seen_at",
    "stipend_text", "eligibility_text", "yc_batch", "team_size", "applicant_count",
    "direct_ats_link", "role_family", "score", "score_reasons", "reject_reason",
]


def _iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.isoformat()


def _dt(s: str | None) -> datetime | None:
    return datetime.fromisoformat(s) if s else None


def connect(path: Path | str) -> sqlite3.Connection:
    p = Path(path)
    if str(p) != ":memory:":
        p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(p))
    conn.row_factory = sqlite3.Row
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    conn.commit()


def table_names(conn: sqlite3.Connection) -> set[str]:
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    return {r["name"] for r in rows}


# ---------- jobs ----------

def job_to_row(j: JobPosting) -> dict:
    return {
        "id": j.id, "source": j.source, "source_id": j.source_id, "title": j.title,
        "company": j.company, "company_slug": j.company_slug, "company_norm": j.company_norm,
        "location": j.location, "is_remote": int(j.is_remote), "url": j.url,
        "apply_url": j.apply_url, "description": j.description,
        "posted_at": _iso(j.posted_at), "first_seen_at": _iso(j.first_seen_at),
        "stipend_text": j.stipend_text, "eligibility_text": j.eligibility_text,
        "yc_batch": j.yc_batch, "team_size": j.team_size,
        "applicant_count": j.applicant_count, "direct_ats_link": int(j.direct_ats_link),
        "role_family": j.role_family, "score": j.score,
        "score_reasons": json.dumps(j.score_reasons), "reject_reason": j.reject_reason,
    }


def row_to_job(r: sqlite3.Row) -> JobPosting:
    d = dict(r)
    return JobPosting(
        id=d["id"], source=d["source"], source_id=d["source_id"], title=d["title"],
        company=d["company"], url=d["url"], company_slug=d["company_slug"],
        location=d["location"], is_remote=bool(d["is_remote"]), apply_url=d["apply_url"],
        description=d["description"], posted_at=_dt(d["posted_at"]),
        first_seen_at=_dt(d["first_seen_at"]), stipend_text=d["stipend_text"],
        eligibility_text=d["eligibility_text"], yc_batch=d["yc_batch"],
        team_size=d["team_size"], applicant_count=d["applicant_count"],
        direct_ats_link=bool(d["direct_ats_link"]), company_norm=d["company_norm"],
        role_family=d["role_family"], score=d["score"],
        score_reasons=json.loads(d["score_reasons"] or "[]"), reject_reason=d["reject_reason"],
    )


def existing_job_ids(conn: sqlite3.Connection, ids: Iterable[str]) -> set[str]:
    ids = list(ids)
    found: set[str] = set()
    for i in range(0, len(ids), 500):
        chunk = ids[i:i + 500]
        q = f"SELECT id FROM jobs WHERE id IN ({','.join('?' * len(chunk))})"
        found.update(r["id"] for r in conn.execute(q, chunk))
    return found


def insert_jobs(conn: sqlite3.Connection, jobs: Iterable[JobPosting]) -> int:
    """Insert new jobs; existing ids are left untouched (first_seen_at is preserved)."""
    cols = ",".join(JOB_COLUMNS)
    ph = ",".join(f":{c}" for c in JOB_COLUMNS)
    n = 0
    for j in jobs:
        row = job_to_row(j)
        if row.get("description"):  # state.db is committed to git (100 MB limit): keep a snippet
            row["description"] = row["description"][:DESC_KEEP]
        cur = conn.execute(f"INSERT OR IGNORE INTO jobs ({cols}) VALUES ({ph})", row)
        n += cur.rowcount
    conn.commit()
    return n


DESC_KEEP = 300
KEEP_DAYS = 45  # > max posting age (14d) and dedupe history (30d)


def compact(conn: sqlite3.Connection) -> None:
    """Trim, prune and vacuum so the committed state.db stays far below GitHub's 100 MB cap.
    Leaves the file byte-identical when there is nothing to do (no spurious state commits)."""
    before = conn.total_changes
    conn.execute("UPDATE jobs SET description = substr(description, 1, ?) "
                 "WHERE length(description) > ?", (DESC_KEEP, DESC_KEEP))
    # rejected postings are no longer stored; remove ones left by older versions
    conn.execute("DELETE FROM jobs WHERE reject_reason IS NOT NULL AND id NOT IN "
                 "(SELECT job_id FROM applied)")
    conn.execute("DELETE FROM jobs WHERE first_seen_at < ? AND id NOT IN "
                 "(SELECT job_id FROM applied)",
                 (_iso(utcnow() - timedelta(days=KEEP_DAYS)),))
    if conn.total_changes == before:
        conn.rollback()
    else:
        conn.commit()
    # VACUUM rewrites the whole file; only do it when there is free space to reclaim
    if conn.execute("PRAGMA freelist_count").fetchone()[0] > 0:
        conn.execute("VACUUM")


def all_jobs(conn: sqlite3.Connection) -> list[JobPosting]:
    return [row_to_job(r) for r in conn.execute("SELECT * FROM jobs")]


def recent_jobs(conn: sqlite3.Connection, days: int) -> list[JobPosting]:
    cutoff = _iso(utcnow() - timedelta(days=days))
    return [row_to_job(r) for r in
            conn.execute("SELECT * FROM jobs WHERE first_seen_at >= ?", (cutoff,))]


def applied_ids(conn: sqlite3.Connection) -> set[str]:
    return {r["job_id"] for r in conn.execute("SELECT job_id FROM applied")}


# ---------- known_slugs ----------

def upsert_slug(conn: sqlite3.Connection, ats: str, slug: str, discovered_from: str,
                tier: str = "warm") -> bool:
    cur = conn.execute(
        "INSERT OR IGNORE INTO known_slugs (ats, slug, discovered_at, discovered_from, poll_tier)"
        " VALUES (?,?,?,?,?)", (ats, slug, _iso(utcnow()), discovered_from, tier))
    return cur.rowcount == 1


def all_slugs(conn: sqlite3.Connection, include_retired: bool = False) -> list[dict]:
    q = "SELECT * FROM known_slugs" + ("" if include_retired else " WHERE retired = 0")
    return [dict(r) for r in conn.execute(q)]


def update_slug(conn: sqlite3.Connection, ats: str, slug: str, **fields) -> None:
    if not fields:
        return
    sets = ",".join(f"{k} = ?" for k in fields)
    conn.execute(f"UPDATE known_slugs SET {sets} WHERE ats = ? AND slug = ?",
                 (*fields.values(), ats, slug))


# ---------- watchers ----------

def get_watcher(conn: sqlite3.Connection, url: str) -> dict | None:
    r = conn.execute("SELECT * FROM watcher_state WHERE url = ?", (url,)).fetchone()
    return dict(r) if r else None


def set_watcher(conn: sqlite3.Connection, url: str, content_hash: str, text: str) -> None:
    conn.execute(
        "INSERT INTO watcher_state (url, content_hash, last_checked_at, content_text)"
        " VALUES (?,?,?,?) ON CONFLICT(url) DO UPDATE SET content_hash=excluded.content_hash,"
        " last_checked_at=excluded.last_checked_at, content_text=excluded.content_text",
        (url, content_hash, _iso(utcnow()), text))


# ---------- gmail ----------

def gmail_seen(conn: sqlite3.Connection, ids: Iterable[str]) -> set[str]:
    ids = list(ids)
    if not ids:
        return set()
    q = f"SELECT message_id FROM gmail_processed WHERE message_id IN ({','.join('?' * len(ids))})"
    return {r["message_id"] for r in conn.execute(q, ids)}


def mark_gmail(conn: sqlite3.Connection, ids: Iterable[str]) -> None:
    now = _iso(utcnow())
    conn.executemany("INSERT OR IGNORE INTO gmail_processed VALUES (?,?)",
                     [(i, now) for i in ids])


# ---------- runs ----------

def start_run(conn: sqlite3.Connection, dry_run: bool) -> int:
    cur = conn.execute("INSERT INTO runs (started_at, dry_run) VALUES (?,?)",
                       (_iso(utcnow()), int(dry_run)))
    conn.commit()
    return cur.lastrowid


def finish_run(conn: sqlite3.Connection, run_id: int, counts: dict, errors: dict) -> None:
    conn.execute("UPDATE runs SET finished_at = ?, counts = ?, errors = ? WHERE id = ?",
                 (_iso(utcnow()), json.dumps(counts), json.dumps(errors), run_id))
    conn.commit()
