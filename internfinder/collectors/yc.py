"""Y Combinator jobs.

The plan specified workatastartup.com. Reality (2026-12-12): workatastartup.com returns
HTTP 406 to non-browser clients, and we do not work around blocks. Fallback: the public
ycombinator.com/jobs role x location pages, which embed the same WaaS job postings as
Inertia JSON (`data-page`). Iterating role x location pages yields far more than the
~20-job landing page the plan warned about.
"""
from __future__ import annotations

import html
import json
import logging
import re
from datetime import timedelta

from ..http import get_client
from ..models import JobPosting, utcnow
from .base import Collector

log = logging.getLogger(__name__)

# ---- endpoints / selectors ----
BASE = "https://www.ycombinator.com"
ROLE_URL = BASE + "/jobs/role/{role}/{location}"
LOCATION_URL = BASE + "/jobs/location/{location}"
COMPANY_URL = BASE + "/companies/{slug}"
DATA_PAGE_RE = re.compile(r'data-page="([^"]+)"')
REL_AGE_RE = re.compile(r"(about|almost|over)?\s*(\d+|a|an)\s+(minute|hour|day|month|year)s?")


def parse_data_page(text: str) -> dict:
    m = DATA_PAGE_RE.search(text)
    if not m:
        raise ValueError("YC page has no data-page payload (layout changed?)")
    return json.loads(html.unescape(m.group(1)))["props"]


def parse_relative(s: str | None):
    """'28 days', 'almost 3 years', 'about 1 month' -> datetime (approx)."""
    if not s:
        return None
    m = REL_AGE_RE.search(s.lower())
    if not m:
        return None
    n = 1 if m.group(2) in ("a", "an") else int(m.group(2))
    unit = m.group(3)
    days = {"minute": 1 / 1440, "hour": 1 / 24, "day": 1, "month": 30, "year": 365}[unit] * n
    return utcnow() - timedelta(days=days)


def company_slug_from(url: str | None) -> str | None:
    m = re.search(r"/companies/([\w-]+)", url or "")
    return m.group(1) if m else None


def to_posting(j: dict) -> JobPosting:
    sid = str(j["id"])
    loc = j.get("location") or ""
    slug = company_slug_from(j.get("companyUrl"))
    enrich = [x for x in (j.get("salaryRange"), j.get("equityRange")) if x]
    desc_bits = [j.get("companyOneLiner") or "", f"Type: {j.get('type') or ''}",
                 f"Role: {j.get('prettyRole') or ''} {j.get('roleSpecificType') or ''}".strip()]
    if j.get("minExperience"):
        desc_bits.append(f"Experience: {j['minExperience']}")
    if j.get("visa"):
        desc_bits.append(f"Visa: {j['visa']}")
    if j.get("minSchoolYear"):
        desc_bits.append(f"Min school year: {j['minSchoolYear']}")
    return JobPosting(
        id=JobPosting.make_id("yc", sid), source="yc", source_id=sid,
        title=(j.get("title") or "").strip(), company=(j.get("companyName") or "").strip(),
        company_slug=slug, location=loc or None, is_remote="remote" in loc.lower(),
        url=BASE + j["url"] if j.get("url", "").startswith("/") else j.get("url", ""),
        apply_url=j.get("applyUrl"), description=". ".join(b for b in desc_bits if b),
        posted_at=parse_relative(j.get("createdAt")),
        stipend_text=" / ".join(enrich) or None, yc_batch=j.get("companyBatchName"),
    )


class YCCollector(Collector):
    name = "yc"

    def collect(self, cfg, db) -> list[JobPosting]:
        sc = cfg.source("yc")
        client = get_client(cfg.http)
        urls = [ROLE_URL.format(role=r, location=loc)
                for r in sc["roles"] for loc in sc["locations"]]
        urls += [LOCATION_URL.format(location=loc) for loc in sc["locations"]
                 if loc != "remote"]
        seen: dict[str, JobPosting] = {}
        for u in urls:
            r = client.get(u)
            if r.status_code == 404:
                log.warning("yc: 404 %s", u)
                continue
            r.raise_for_status()
            for j in parse_data_page(r.text).get("jobPostings") or []:
                p = to_posting(j)
                seen.setdefault(p.id, p)
        jobs = list(seen.values())
        self._enrich_team_size(client, jobs, int(sc.get("max_company_lookups", 0)))
        return jobs

    @staticmethod
    def _enrich_team_size(client, jobs: list[JobPosting], cap: int) -> None:
        """Company pages give team_size. Capped; prioritise intern-ish postings."""
        if cap <= 0:
            return
        intern_first = sorted(jobs, key=lambda j: "intern" not in j.title.lower())
        cache: dict[str, int | None] = {}
        for j in intern_first:
            if not j.company_slug:
                continue
            if j.company_slug not in cache:
                if len(cache) >= cap:
                    continue
                try:
                    r = client.get(COMPANY_URL.format(slug=j.company_slug))
                    cache[j.company_slug] = (parse_data_page(r.text).get("company") or {}
                                             ).get("team_size") if r.status_code == 200 else None
                except Exception as e:  # enrichment is best-effort
                    log.warning("yc: company lookup failed for %s: %s", j.company_slug, e)
                    cache[j.company_slug] = None
            j.team_size = cache[j.company_slug]
