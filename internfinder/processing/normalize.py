"""Collector output -> canonical, comparable JobPosting."""
from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta

from ..models import JobPosting
from .text import find_kw

COMPANY_SUFFIXES = {"pvt", "private", "ltd", "limited", "inc", "llc", "llp", "technologies",
                    "technology", "corp", "corporation", "plc", "gmbh", "co"}

REL_RE = re.compile(r"(\d+|a|an)\+?\s*(minute|hour|day|week|month|year)s?", re.IGNORECASE)
UNIT_DAYS = {"minute": 0, "hour": 0, "day": 1, "week": 7, "month": 30, "year": 365}

_RANGE = r"(\d{1,2})\s*(?:\+|plus)?\s*(?:(?:-|–|to)\s*\d{1,2}\s*\+?\s*)?(?:years?|yrs?)"
YEARS_BEFORE = re.compile(_RANGE + r"(?:\s+of)?(?:\s+[\w-]+){0,3}?\s+experience", re.IGNORECASE)
YEARS_AFTER = re.compile(
    r"experience\s*(?:required|needed)?\s*[:\-–]?\s*(?:of\s+|min(?:imum)?\.?\s+|at least\s+)?"
    + _RANGE, re.IGNORECASE)


def company_norm(name: str | None) -> str:
    s = re.sub(r"[^\w\s&]", " ", (name or "").lower())
    words = [w for w in s.split() if w not in COMPANY_SUFFIXES]
    return " ".join(words)


def parse_relative_date(text: str | None, now: datetime) -> datetime | None:
    if not text:
        return None
    t = text.lower()
    if "today" in t or "just now" in t:
        return now
    if "yesterday" in t:
        return now - timedelta(days=1)
    m = REL_RE.search(t)
    if not m:
        return None
    n = 1 if m.group(1) in ("a", "an") else int(m.group(1))
    unit = m.group(2).lower()
    if unit in ("minute", "hour"):
        return now - timedelta(hours=n if unit == "hour" else 0)
    return now - timedelta(days=UNIT_DAYS[unit] * n)


def extract_years(text: str | None) -> int | None:
    if not text:
        return None
    vals = [int(m.group(1)) for pat in (YEARS_BEFORE, YEARS_AFTER) for m in pat.finditer(text)]
    return max(vals) if vals else None


def _utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def role_family(title: str, roles: dict[str, list[str]]) -> str | None:
    for fam, kws in roles.items():
        if find_kw(title, kws):
            return fam
    return None


def normalize(j: JobPosting, now: datetime) -> JobPosting:
    j.title = re.sub(r"\s+", " ", j.title or "").strip()
    j.company = re.sub(r"\s+", " ", j.company or "").strip()
    j.company_norm = company_norm(j.company)
    j.posted_at = _utc(j.posted_at)
    j.first_seen_at = _utc(j.first_seen_at) or now
    if j.posted_at and j.posted_at > now + timedelta(days=1):
        j.posted_at = now  # clock skew / bad data
    j.years_experience = extract_years(f"{j.title}. {j.description or ''}")
    if not j.merged_ids:
        j.merged_ids = [j.id]
    return j
