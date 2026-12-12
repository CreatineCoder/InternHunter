"""Exact + cross-source dedupe. Merge, don't drop; keep the best apply path."""
from __future__ import annotations

import copy
import re
from collections import defaultdict
from dataclasses import fields

from rapidfuzz import fuzz

from ..models import JobPosting

CITY_SYNONYMS = {"bangalore": "bengaluru", "gurgaon": "gurugram", "bombay": "mumbai",
                 "new delhi": "delhi", "work from home": "remote", "wfh": "remote"}
JOBBOARD_RANK = {"unstop": 2, "yc": 2, "internshala": 2}
ENRICH_FIELDS = ["company_slug", "location", "apply_url", "posted_at", "stipend_text",
                 "eligibility_text", "yc_batch", "team_size", "applicant_count", "description",
                 "years_experience"]


def link_rank(source: str) -> int:
    """direct ATS (0) > company careers page (1) > Unstop/YC/Internshala (2) > LinkedIn etc (3)"""
    if source.startswith("ats:"):
        return 0
    if source == "careers":
        return 1
    return JOBBOARD_RANK.get(source, 3)


def location_norm(loc: str | None) -> str | None:
    if not loc:
        return None
    t = loc.lower()
    if re.search(r"remote|work from home|wfh", t):
        return "remote"
    first = re.split(r"[,/(|]", t)[0].strip()
    return CITY_SYNONYMS.get(first, first) or None


def title_norm(t: str) -> str:
    t = t.lower()
    t = re.sub(r"\binternship\b", "intern", t)
    t = re.sub(r"[^\w\s]", " ", t)
    return " ".join(t.split())


def _same(a: JobPosting, b: JobPosting, threshold: int) -> bool:
    if not a.company_norm or not b.company_norm:
        return False
    if a.company_norm != b.company_norm and fuzz.ratio(a.company_norm, b.company_norm) < 92:
        return False
    la, lb = location_norm(a.location), location_norm(b.location)
    if la and lb and la != lb:
        return False
    return fuzz.token_sort_ratio(title_norm(a.title), title_norm(b.title)) >= threshold


def _combine(group: list[JobPosting]) -> JobPosting:
    group = sorted(group, key=lambda j: link_rank(j.source))
    base = copy.copy(group[0])
    base.merged_ids = sorted({i for j in group for i in (j.merged_ids or [j.id])})
    base.score_reasons = list(base.score_reasons)
    for f in ENRICH_FIELDS:
        vals = [getattr(j, f) for j in group if getattr(j, f) not in (None, "")]
        if not vals:
            continue
        if f == "applicant_count" or f == "posted_at":
            setattr(base, f, min(vals))
        elif f == "description":
            setattr(base, f, max(vals, key=len))
        elif getattr(base, f) in (None, ""):
            setattr(base, f, vals[0])
    base.direct_ats_link = any(j.direct_ats_link for j in group)
    base.is_remote = base.is_remote or any(j.is_remote for j in group)
    if base.direct_ats_link and not base.apply_url:
        base.apply_url = base.url
    return base


def merge(jobs: list[JobPosting], threshold: int) -> list[JobPosting]:
    # 1) exact on id
    by_id: dict[str, list[JobPosting]] = defaultdict(list)
    for j in jobs:
        by_id[j.id].append(j)
    uniq = [_combine(g) if len(g) > 1 else g[0] for g in by_id.values()]
    # 2) cross-source fuzzy within company buckets (union-find)
    buckets: dict[str, list[int]] = defaultdict(list)
    for i, j in enumerate(uniq):
        buckets[(j.company_norm or "")[:4]].append(i)
    parent = list(range(len(uniq)))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for idxs in buckets.values():
        for a_i, a in enumerate(idxs):
            for b in idxs[a_i + 1:]:
                if find(a) != find(b) and _same(uniq[a], uniq[b], threshold):
                    parent[find(b)] = find(a)
    groups: dict[int, list[JobPosting]] = defaultdict(list)
    for i, j in enumerate(uniq):
        groups[find(i)].append(j)
    return [_combine(g) if len(g) > 1 else g[0] for g in groups.values()]


def drop_seen(jobs: list[JobPosting], existing_ids: set[str], history: list[JobPosting],
              threshold: int) -> list[JobPosting]:
    """Remove anything already delivered in a previous run (by id or fuzzy match)."""
    hist_by_bucket: dict[str, list[JobPosting]] = defaultdict(list)
    for h in history:
        hist_by_bucket[(h.company_norm or "")[:4]].append(h)
    out = []
    for j in jobs:
        if any(i in existing_ids for i in (j.merged_ids or [j.id])):
            continue
        if any(_same(j, h, threshold) for h in hist_by_bucket[(j.company_norm or "")[:4]]):
            continue
        out.append(j)
    return out


assert {f.name for f in fields(JobPosting)} >= set(ENRICH_FIELDS)
