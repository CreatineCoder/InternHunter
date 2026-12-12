"""normalize -> dedupe -> filter -> score, as one pure function."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from ..config import Config
from ..models import JobPosting
from . import dedupe, filters, normalize, scorer


@dataclass
class Result:
    ranked: list[JobPosting]                      # survivors, best first
    rejected: list[JobPosting] = field(default_factory=list)
    already_seen: int = 0
    merged_away: int = 0


def process(jobs: list[JobPosting], cfg: Config, now: datetime,
            existing_ids: set[str] | None = None, history: list[JobPosting] | None = None,
            hot_companies: set[str] | None = None) -> Result:
    normed = [normalize.normalize(j, now) for j in jobs]
    merged = dedupe.merge(normed, cfg.fuzzy_title_threshold)
    hist = [normalize.normalize(h, now) for h in (history or [])]
    fresh = dedupe.drop_seen(merged, existing_ids or set(), hist, cfg.fuzzy_title_threshold)
    keep, rejected = filters.apply(fresh, cfg.filters, now)
    for j in keep:
        j.role_family = normalize.role_family(j.title, cfg.roles)
    ctx = scorer.Context(filters=cfg.filters, roles=cfg.roles, now=now,
                         hot_companies=set(hot_companies or ()))
    ranked = scorer.rank(keep, cfg.weights, ctx)
    return Result(ranked=ranked, rejected=rejected, already_seen=len(merged) - len(fresh),
                  merged_away=len(normed) - len(merged))
