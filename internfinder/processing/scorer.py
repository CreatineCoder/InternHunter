"""Deterministic rule-based scoring. Weights from weights.yaml. No LLM, no network.
Every point added appends a human-readable reason (shown in the digest)."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from ..config import FiltersConfig, WeightsConfig
from ..models import JobPosting
from .normalize import company_norm
from .text import find_kw

MASS_HIRING = re.compile(
    r"multiple openings|bulk hiring|mass hiring|walk-?in|\b\d{2,}\s+(?:openings|positions|"
    r"vacancies|interns)\b|hiring for \d{2,}", re.IGNORECASE)
UNPAID = re.compile(r"\bunpaid\b|\bno stipend\b", re.IGNORECASE)


@dataclass
class Context:
    filters: FiltersConfig
    roles: dict[str, list[str]]
    now: datetime
    hot_companies: set[str] = field(default_factory=set)


def score(job: JobPosting, w: WeightsConfig, ctx: Context) -> tuple[int, list[str]]:
    total = 0
    reasons: list[str] = []

    def add(points: int, why: str) -> None:
        nonlocal total
        if points:
            total += points
            reasons.append(f"{'+' if points > 0 else ''}{points} {why}")

    if job.role_family:
        add(w.role_family_match, f"role family: {job.role_family}")
        add(w.role_family_bonus.get(job.role_family, 0), f"priority: {job.role_family}")
    if find_kw(job.title, ctx.filters.intern_signals):
        add(w.intern_or_trainee, "intern/trainee in title")
    blob = f"{job.title} {job.eligibility_text or ''} {job.description or ''}"
    if "2028" in blob:
        add(w.batch_2028_mentioned, "batch 2028 mentioned")
    if job.applicant_count is not None and job.applicant_count < 10:
        add(w.under_10_applicants, f"under 10 applicants ({job.applicant_count})")
    if job.direct_ats_link:
        add(w.direct_ats_link, "direct ATS link")
    if job.yc_batch:
        add(w.yc_company, f"YC company ({job.yc_batch})")
    if job.posted_at and ctx.now - job.posted_at <= timedelta(hours=48):
        add(w.posted_within_48h, "posted within 48h")
    targets = {company_norm(t) for t in w.targets}
    cn = job.company_norm or company_norm(job.company)
    if cn and (cn in targets or cn in ctx.hot_companies
               or (job.company_slug and job.company_slug.lower() in ctx.hot_companies)):
        add(w.company_in_targets, "target company")
    if sector := find_kw(f"{job.company} {job.description or ''}", ctx.filters.target_sectors):
        add(w.sector_match, f"sector match: {sector}")
    lo, hi = ctx.filters.team_size_band
    if job.team_size is not None and lo <= job.team_size <= hi:
        add(w.team_size_in_band, f"team size in band ({job.team_size})")
    if MASS_HIRING.search(job.description or ""):
        add(w.mass_hiring_signal, "mass hiring signal")
    if UNPAID.search(f"{job.stipend_text or ''} {job.description or ''}"):
        add(w.unpaid, "unpaid")
    # Top is reserved for target roles: an off-family job can reach Borderline at most.
    if not job.role_family and total >= w.digest_top_threshold:
        capped = w.digest_top_threshold - 1
        reasons.append(f"capped {total}->{capped}: no role family match")
        total = capped
    return total, reasons


def rank(jobs: list[JobPosting], w: WeightsConfig, ctx: Context) -> list[JobPosting]:
    for j in jobs:
        j.score, j.score_reasons = score(j, w, ctx)
    return sorted(jobs, key=lambda j: (-(j.score or 0),
                                       -(j.posted_at.timestamp() if j.posted_at else 0), j.id))
