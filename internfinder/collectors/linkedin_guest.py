"""LinkedIn, logged-out guest endpoint ONLY. Never log in, never send cookies.

Backends (config `backend`): `guest` (our parser, default) or `jobspy` (python-jobspy,
LinkedIn + Indeed). Both sit behind this one Collector.
"""
from __future__ import annotations

import logging
import re
from datetime import datetime

from bs4 import BeautifulSoup

from ..http import get_client
from ..models import JobPosting
from .base import Collector

log = logging.getLogger(__name__)

# ---- endpoint / selectors (these rot; fix them here) ----
SEARCH_URL = "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search"
# Plan said 25/page; verified 2026-12-12 the endpoint returns 10 cards and `start` must step
# by 10 (stepping 25 silently skips 15). Overridable via sources.yaml `page_size`.
PAGE_SIZE = 10
SEL_CARD = "div.base-card"
SEL_TITLE = "h3.base-search-card__title"
SEL_COMPANY = "h4.base-search-card__subtitle a"
SEL_COMPANY_FALLBACK = "h4.base-search-card__subtitle"
SEL_LOCATION = "span.job-search-card__location"
SEL_TIME = "time"
SEL_LINK = "a.base-card__full-link"
SEL_BENEFIT = "span.job-posting-benefits__text"
URN_RE = re.compile(r"jobPosting:(\d+)")
COMPANY_SLUG_RE = re.compile(r"linkedin\.com/company/([\w-]+)")


def _clean_url(u: str) -> str:
    return u.split("?", 1)[0] if u else u


def parse_cards(html: str) -> list[JobPosting]:
    soup = BeautifulSoup(html, "lxml")
    out = []
    for c in soup.select(SEL_CARD):
        m = URN_RE.search(c.get("data-entity-urn") or "")
        title_el, link = c.select_one(SEL_TITLE), c.select_one(SEL_LINK)
        if not m or not title_el or not link:
            continue
        comp = c.select_one(SEL_COMPANY) or c.select_one(SEL_COMPANY_FALLBACK)
        loc_el, time_el = c.select_one(SEL_LOCATION), c.select_one(SEL_TIME)
        loc = loc_el.get_text(strip=True) if loc_el else None
        posted = None
        if time_el and time_el.get("datetime"):
            try:
                posted = datetime.fromisoformat(time_el["datetime"])
            except ValueError:
                pass
        ben = c.select_one(SEL_BENEFIT)
        slug = None
        if comp is not None and comp.name == "a":
            sm = COMPANY_SLUG_RE.search(comp.get("href") or "")
            slug = sm.group(1) if sm else None
        sid = m.group(1)
        out.append(JobPosting(
            id=JobPosting.make_id("linkedin", sid), source="linkedin", source_id=sid,
            title=title_el.get_text(strip=True),
            company=comp.get_text(strip=True) if comp else "", company_slug=slug,
            location=loc, is_remote=bool(loc and "remote" in loc.lower()),
            url=_clean_url(link.get("href", "")), apply_url=None,
            description=ben.get_text(strip=True) if ben else None, posted_at=posted))
    return out


def build_queries(cfg) -> list[dict]:
    """One query per role family (not one mega-boolean), x geoId, plus an f_EA pass."""
    sc = cfg.source("linkedin_guest")
    suffix = sc.get("intern_keyword_suffix", "intern")
    queries = []
    for fam, kws in cfg.roles.items():
        kw = f"{kws[0]} {suffix}".strip()
        for geo_name, geo in sc["geo_ids"].items():
            base = {"keywords": kw, "location": geo_name.title(), "geoId": geo,
                    "f_TPR": sc["f_TPR"], "_family": fam}
            queries.append(base)
            if sc.get("under_10_applicants_pass"):
                queries.append({**base, "f_EA": "true", "_pass": "under10"})
    ids = sc.get("company_ids") or []
    if ids:  # optional company-targeted pass; system works with none
        for geo_name, geo in sc["geo_ids"].items():
            queries.append({"keywords": suffix, "geoId": geo, "f_TPR": sc["f_TPR"],
                            "f_C": ",".join(map(str, ids)), "_family": None})
    return queries


class LinkedInGuestCollector(Collector):
    name = "linkedin_guest"

    def collect(self, cfg, db) -> list[JobPosting]:
        sc = cfg.source("linkedin_guest")
        if sc.get("backend", "guest") == "jobspy":
            return JobSpyReader().collect(cfg, db)
        client = get_client(cfg.http)
        page_size = int(sc.get("page_size", PAGE_SIZE))
        seen: dict[str, JobPosting] = {}
        for q in build_queries(cfg):
            under10 = q.get("_pass") == "under10"
            params = {k: v for k, v in q.items() if not k.startswith("_")}
            for page in range(int(sc["max_pages"])):
                params["start"] = page * page_size
                r = client.get(SEARCH_URL, params=params)
                if r.status_code == 429:
                    # do not try harder; report and stop this collector for the run
                    raise RuntimeError("LinkedIn guest endpoint rate-limited (429)")
                if r.status_code in (400, 404):
                    break
                r.raise_for_status()
                cards = parse_cards(r.text)
                for j in cards:
                    if under10:
                        j.applicant_count = j.applicant_count or 9  # f_EA: under 10 applicants
                    prev = seen.get(j.id)
                    if prev is None:
                        seen[j.id] = j
                    elif under10 and prev.applicant_count is None:
                        prev.applicant_count = 9
                if len(cards) < page_size:
                    break
        return list(seen.values())


class JobSpyReader:
    """python-jobspy as a secondary LinkedIn + Indeed reader. We don't write an Indeed parser."""

    def collect(self, cfg, db) -> list[JobPosting]:
        from jobspy import scrape_jobs  # heavy import; only when selected

        sc = cfg.source("linkedin_guest")
        out: dict[str, JobPosting] = {}
        hours = 168
        m = re.match(r"r(\d+)", str(sc.get("f_TPR", "")))
        if m:
            hours = max(24, int(m.group(1)) // 3600)
        for fam, kws in cfg.roles.items():
            df = scrape_jobs(site_name=sc.get("jobspy_sites", ["linkedin", "indeed"]),
                             search_term=f"{kws[0]} {sc.get('intern_keyword_suffix', 'intern')}",
                             location="India", country_indeed="India",
                             results_wanted=int(sc.get("jobspy_results", 30)),
                             hours_old=hours, linkedin_fetch_description=False)
            for rec in df.to_dict("records"):
                site = str(rec.get("site") or "jobspy")
                sid = str(rec.get("id") or rec.get("job_url"))
                src = "linkedin" if site == "linkedin" else f"jobspy:{site}"
                sid = sid.removeprefix("li-").removeprefix("in-")
                posted = rec.get("date_posted")
                posted = datetime.combine(posted, datetime.min.time()) \
                    if posted is not None and not isinstance(posted, datetime) and \
                    str(posted) not in ("NaT", "nan") else None
                url = str(rec.get("job_url") or "")
                direct = rec.get("job_url_direct")
                loc = rec.get("location")
                j = JobPosting(id=JobPosting.make_id(src, sid), source=src, source_id=sid,
                               title=str(rec.get("title") or ""),
                               company=str(rec.get("company") or ""),
                               location=str(loc) if loc else None,
                               is_remote=bool(rec.get("is_remote")), url=url,
                               apply_url=str(direct) if direct and str(direct) != "nan" else None,
                               description=str(rec.get("description") or "") or None,
                               posted_at=posted)
                out.setdefault(j.id, j)
        return list(out.values())
