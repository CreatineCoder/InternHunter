"""Hard gates. Pure functions: return a rejection reason string, or None to keep."""
from __future__ import annotations

import re
from datetime import datetime, timedelta

from ..config import FiltersConfig
from ..models import JobPosting
from .text import clean, find_kw

FOREIGN_REMOTE = re.compile(
    r"\b(us|usa|u\.s\.|united states|uk|united kingdom|europe|eu|emea|canada|latam|americas|"
    r"apac only|germany|singapore|australia)\b", re.IGNORECASE)
INDIA_CODE = re.compile(r"(?:^|[\s,(/])IN(?:$|[\s,)/])")  # YC writes 'IN' for India


def location_ok(j: JobPosting, f: FiltersConfig) -> bool:
    loc = j.location
    if not loc:
        return True  # unknown: let scoring and the human decide
    if find_kw(loc, f.allowed_locations) or INDIA_CODE.search(loc):
        if find_kw(loc, ["remote"]) and not find_kw(loc, [x for x in f.allowed_locations
                                                          if x != "remote"]) \
                and FOREIGN_REMOTE.search(loc) and not INDIA_CODE.search(loc):
            return False  # "Remote (US)"
        return True
    return False


def has_intern_signal(j: JobPosting, f: FiltersConfig, title_only: bool = False) -> bool:
    if find_kw(j.title, f.intern_signals):
        return True
    return not title_only and bool(find_kw((j.description or "")[:3000], f.intern_signals))


def job_gate(j: JobPosting, f: FiltersConfig, now: datetime) -> str | None:
    if j.posted_at and now - j.posted_at > timedelta(days=f.max_posting_age_days):
        return f"too old ({(now - j.posted_at).days}d)"
    if kw := find_kw(j.title, f.title_blocklist):
        return f"title blocklist: {kw}"
    title_intern = has_intern_signal(j, f, title_only=True)
    for kw in f.seniority_blocklist:
        if find_kw(j.title, [kw]):
            if title_intern and kw in f.seniority_exempt_if_intern:
                continue
            return f"seniority: {kw}"
    if j.years_experience is not None and j.years_experience > f.max_years_experience:
        return f"experience {j.years_experience}y > {f.max_years_experience}y"
    if not location_ok(j, f):
        return f"location not allowed: {j.location}"
    if f.require_intern_signal and not has_intern_signal(j, f):
        return "no intern signal"
    return None


def yc_batch_year(batch: str | None) -> int | None:
    if not batch:
        return None
    m = re.search(r"(\d{4})", batch)
    if m:
        return int(m.group(1))
    m = re.search(r"[A-Za-z]+\s*(\d{2})\b", batch)
    return 2000 + int(m.group(1)) if m else None


def company_gate(j: JobPosting, f: FiltersConfig) -> str | None:
    name = clean(j.company)
    for kw in f.company_blocklist_keywords:
        if kw in name:
            return f"company blocklist: {kw}"
    if j.yc_batch:
        y = yc_batch_year(j.yc_batch)
        if y is not None and y < f.yc_min_batch_year:
            return f"yc batch too old: {j.yc_batch}"
    lo, hi = f.team_size_band
    if j.team_size is not None and not lo <= j.team_size <= hi and j.yc_batch:
        return f"team size out of band: {j.team_size}"
    return None


def apply(jobs: list[JobPosting], f: FiltersConfig, now: datetime
          ) -> tuple[list[JobPosting], list[JobPosting]]:
    keep, rejected = [], []
    for j in jobs:
        reason = job_gate(j, f, now) or company_gate(j, f)
        if reason:
            j.reject_reason = reason
            rejected.append(j)
        else:
            keep.append(j)
    return keep, rejected
