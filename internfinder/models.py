"""Canonical data model. Flat and boring on purpose."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime


def utcnow() -> datetime:
    return datetime.now(UTC)


@dataclass
class JobPosting:
    id: str                 # f"{source}:{source_id}" stable across runs
    source: str             # unstop | yc | linkedin | ats:greenhouse | ...
    source_id: str
    title: str
    company: str
    url: str
    company_slug: str | None = None
    location: str | None = None
    is_remote: bool = False
    apply_url: str | None = None
    description: str | None = None
    posted_at: datetime | None = None
    first_seen_at: datetime = field(default_factory=utcnow)
    # enrichment, nullable
    stipend_text: str | None = None
    eligibility_text: str | None = None
    yc_batch: str | None = None
    team_size: int | None = None
    applicant_count: int | None = None
    direct_ats_link: bool = False
    # derived during normalize
    company_norm: str | None = None
    years_experience: int | None = None
    # pipeline outputs
    role_family: str | None = None
    score: int | None = None
    score_reasons: list[str] = field(default_factory=list)
    reject_reason: str | None = None
    merged_ids: list[str] = field(default_factory=list)  # all ids folded in by dedupe

    @staticmethod
    def make_id(source: str, source_id: str) -> str:
        return f"{source}:{source_id}"


@dataclass
class WatcherEvent:
    url: str
    label: str
    content_hash: str
    changed_at: datetime
    diff_summary: str
