"""Self-expanding loop: every apply URL we see may reveal a company's whole ATS board."""
from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterable

from .. import db as dbm
from ..models import JobPosting

# ---- patterns (these rot; keep them here) ----
_SLUG = r"(?P<slug>[A-Za-z0-9][\w.-]*?)"
_END = r"(?=[/?#\"'\s)]|$)"
PATTERNS: list[tuple[str, re.Pattern]] = [
    ("greenhouse", re.compile(r"(?:job-)?boards(?:\.eu)?\.greenhouse\.io/(?:embed/job_board\?for=)?"
                              + _SLUG + _END)),
    ("greenhouse", re.compile(r"boards-api\.greenhouse\.io/v1/boards/" + _SLUG + _END)),
    ("lever", re.compile(r"jobs(?:\.eu)?\.lever\.co/" + _SLUG + _END)),
    ("lever", re.compile(r"api(?:\.eu)?\.lever\.co/v0/postings/" + _SLUG + _END)),
    ("ashby", re.compile(r"jobs\.ashbyhq\.com/" + _SLUG + _END)),
    ("workable", re.compile(r"apply\.workable\.com/" + _SLUG + _END)),
    ("smartrecruiters", re.compile(r"(?:jobs|careers)\.smartrecruiters\.com/" + _SLUG + _END)),
]
# Workday public URL: https://{tenant}.wd5.myworkdayjobs.com/[en-US/]{site}/job/...
WORKDAY_PUBLIC = re.compile(
    r"(?P<host>(?P<tenant>[\w-]+)\.wd\d+\.myworkdayjobs\.com)/(?:[a-z]{2}-[A-Z]{2}/)?"
    r"(?P<site>[\w-]+)")
# Workday API URL: {host}/wday/cxs/{tenant}/{site}/...
WORKDAY_CXS = re.compile(
    r"(?P<host>[\w.-]*myworkdayjobs\.com)/wday/cxs/(?P<tenant>[\w-]+)/(?P<site>[\w-]+)")

# path segments that are not company slugs
NOT_SLUGS = {"embed", "v1", "api", "jobs", "job", "en-us", "search", "wday", "login", "careers",
             "j", "o", "apply", "static", "assets", "favicon.ico", "robots.txt"}


def extract_slugs(text: str) -> set[tuple[str, str]]:
    """Return {(ats, slug)} found in a URL or blob of text."""
    found: set[tuple[str, str]] = set()
    if not text:
        return found
    for ats, pat in PATTERNS:
        for m in pat.finditer(text):
            slug = m.group("slug").lower().rstrip(".")
            if slug and slug not in NOT_SLUGS:
                found.add((ats, slug))
    for pat in (WORKDAY_CXS, WORKDAY_PUBLIC):
        for m in pat.finditer(text):
            site = m.group("site")
            if site.lower() in NOT_SLUGS:
                continue
            found.add(("workday", f"{m.group('host').lower()}|{m.group('tenant')}|{site}"))
    return found


def harvest(conn: sqlite3.Connection, jobs: Iterable[JobPosting]) -> list[tuple[str, str]]:
    """Insert newly discovered slugs (tier warm). Returns the new ones."""
    new: list[tuple[str, str]] = []
    for j in jobs:
        for ats, slug in extract_slugs(f"{j.apply_url or ''} {j.url or ''}"):
            if dbm.upsert_slug(conn, ats, slug, discovered_from=j.id, tier="warm"):
                new.append((ats, slug))
    conn.commit()
    return new
