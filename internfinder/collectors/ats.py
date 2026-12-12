"""Direct ATS boards. Per-company by construction; slugs come from discovery/."""
from __future__ import annotations

import logging
import re
import time
from datetime import UTC, datetime, timedelta

import httpx
from bs4 import BeautifulSoup
from dateutil import parser as dparser

from ..discovery import slug_index
from ..http import get_client
from ..models import JobPosting, utcnow
from .base import Collector

log = logging.getLogger(__name__)

# ---- endpoints (these rot; keep them here) ----
GREENHOUSE_URL = "https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true"
GREENHOUSE_BOARD_URL = "https://boards-api.greenhouse.io/v1/boards/{slug}"
LEVER_URL = "https://api.lever.co/v0/postings/{slug}?mode=json"
ASHBY_URL = "https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=true"
WORKABLE_URL = "https://apply.workable.com/api/v1/widget/accounts/{slug}"
SMARTRECRUITERS_URL = "https://api.smartrecruiters.com/v1/companies/{slug}/postings?limit=100"
WORKDAY_URL = "https://{host}/wday/cxs/{tenant}/{site}/jobs"
WORKDAY_PUBLIC = "https://{host}/en-US/{site}{path}"
WORKDAY_SEARCH = "intern"
WORKDAY_PAGE = 20
WORKDAY_MAX_PAGES = 5


class NotFound(Exception):
    pass


def _html_text(s: str | None) -> str | None:
    if not s:
        return None
    import html as _h
    return BeautifulSoup(_h.unescape(s), "lxml").get_text(" ", strip=True)


def _dt(v) -> datetime | None:
    if v is None or v == "":
        return None
    try:
        if isinstance(v, (int, float)):
            return datetime.fromtimestamp(v / 1000 if v > 1e11 else v, tz=UTC)
        return dparser.parse(v)
    except (ValueError, OverflowError, TypeError):
        return None


def _pretty(slug: str) -> str:
    return re.sub(r"[-_]+", " ", slug).title()


def _remote(loc: str | None) -> bool:
    return bool(loc) and bool(re.search(r"remote|work from home|anywhere", loc, re.IGNORECASE))


def _get_json(client, url, **kw):
    r = client.get(url, **kw)
    if r.status_code == 404:
        raise NotFound(url)
    r.raise_for_status()
    return r.json()


def _mk(ats: str, slug: str, sid: str, **kw) -> JobPosting:
    src = f"ats:{ats}"
    loc = kw.get("location")
    kw.setdefault("is_remote", _remote(loc))
    return JobPosting(id=JobPosting.make_id(src, f"{slug}:{sid}"), source=src,
                      source_id=f"{slug}:{sid}", company_slug=slug, direct_ats_link=True, **kw)


def read_greenhouse(client, slug: str) -> list[JobPosting]:
    data = _get_json(client, GREENHOUSE_URL.format(slug=slug))
    out = []
    for j in data.get("jobs") or []:
        loc = (j.get("location") or {}).get("name")
        out.append(_mk("greenhouse", slug, str(j["id"]), title=j.get("title", ""),
                       company=j.get("company_name") or _pretty(slug), location=loc,
                       url=j.get("absolute_url", ""), apply_url=j.get("absolute_url"),
                       description=_html_text(j.get("content")),
                       posted_at=_dt(j.get("first_published") or j.get("updated_at"))))
    return out


def read_lever(client, slug: str) -> list[JobPosting]:
    data = _get_json(client, LEVER_URL.format(slug=slug))
    out = []
    for j in data or []:
        cat = j.get("categories") or {}
        loc = cat.get("location") or ", ".join(cat.get("allLocations") or [])
        desc = j.get("descriptionPlain") or ""
        if cat.get("commitment"):
            desc = f"Commitment: {cat['commitment']}. {desc}"
        out.append(_mk("lever", slug, j["id"], title=j.get("text", ""), company=_pretty(slug),
                       location=loc or None, url=j.get("hostedUrl", ""),
                       apply_url=j.get("applyUrl"), description=desc or None,
                       posted_at=_dt(j.get("createdAt")),
                       is_remote=j.get("workplaceType") == "remote" or _remote(loc)))
    return out


def read_ashby(client, slug: str) -> list[JobPosting]:
    data = _get_json(client, ASHBY_URL.format(slug=slug))
    out = []
    for j in data.get("jobs") or []:
        if j.get("isListed") is False:
            continue
        loc = j.get("location")
        comp = (j.get("compensation") or {}).get("compensationTierSummary")
        desc = j.get("descriptionPlain") or ""
        if j.get("employmentType"):
            desc = f"Employment type: {j['employmentType']}. {desc}"
        out.append(_mk("ashby", slug, j["id"], title=j.get("title", ""), company=_pretty(slug),
                       location=loc, url=j.get("jobUrl", ""), apply_url=j.get("applyUrl"),
                       description=desc or None, posted_at=_dt(j.get("publishedAt")),
                       stipend_text=comp, is_remote=bool(j.get("isRemote")) or _remote(loc)))
    return out


def read_workable(client, slug: str) -> list[JobPosting]:
    data = _get_json(client, WORKABLE_URL.format(slug=slug))
    company = data.get("name") or _pretty(slug)
    out = []
    for j in data.get("jobs") or []:
        loc = ", ".join(x for x in (j.get("city"), j.get("country")) if x) or None
        url = j.get("url") or j.get("shortlink") or ""
        out.append(_mk("workable", slug, j.get("shortcode") or url, title=j.get("title", ""),
                       company=company, location=loc, url=url, apply_url=url,
                       description=_html_text(j.get("description")),
                       posted_at=_dt(j.get("published_on") or j.get("created_at")),
                       is_remote=bool(j.get("telecommuting")) or _remote(loc)))
    return out


def read_smartrecruiters(client, slug: str) -> list[JobPosting]:
    data = _get_json(client, SMARTRECRUITERS_URL.format(slug=slug))
    out = []
    for j in data.get("content") or []:
        locd = j.get("location") or {}
        loc = ", ".join(x for x in (locd.get("city"), locd.get("country")) if x) or None
        url = f"https://jobs.smartrecruiters.com/{slug}/{j['id']}"
        out.append(_mk("smartrecruiters", slug, str(j["id"]), title=j.get("name", ""),
                       company=(j.get("company") or {}).get("name") or _pretty(slug),
                       location=loc, url=url, apply_url=url, description=None,
                       posted_at=_dt(j.get("releasedDate")),
                       is_remote=bool(locd.get("remote")) or _remote(loc)))
    return out


_POSTED_RE = re.compile(r"(\d+)\+?\s+days?", re.IGNORECASE)


def _workday_posted(s: str | None) -> datetime | None:
    if not s:
        return None
    s = s.lower()
    if "today" in s:
        return utcnow()
    if "yesterday" in s:
        return utcnow() - timedelta(days=1)
    m = _POSTED_RE.search(s)
    return utcnow() - timedelta(days=int(m.group(1))) if m else None


def read_workday(client, key: str) -> list[JobPosting]:
    host, tenant, site = key.split("|")
    url = WORKDAY_URL.format(host=host, tenant=tenant, site=site)
    out = []
    for page in range(WORKDAY_MAX_PAGES):
        r = client.post(url, json={"appliedFacets": {}, "limit": WORKDAY_PAGE,
                                   "offset": page * WORKDAY_PAGE, "searchText": WORKDAY_SEARCH})
        if r.status_code == 404:
            raise NotFound(url)
        r.raise_for_status()
        posts = r.json().get("jobPostings") or []
        for j in posts:
            path = j.get("externalPath") or ""
            pub = WORKDAY_PUBLIC.format(host=host, site=site, path=path)
            loc = j.get("locationsText")
            out.append(_mk("workday", key, path.rsplit("/", 1)[-1] or pub,
                           title=j.get("title", ""), company=_pretty(tenant), location=loc,
                           url=pub, apply_url=pub, description=None,
                           posted_at=_workday_posted(j.get("postedOn"))))
        if len(posts) < WORKDAY_PAGE:
            break
    return out


READERS = {
    "greenhouse": read_greenhouse, "lever": read_lever, "ashby": read_ashby,
    "workable": read_workable, "smartrecruiters": read_smartrecruiters, "workday": read_workday,
}


def is_intern_like(j: JobPosting, signals: list[str]) -> bool:
    blob = f"{j.title} {(j.description or '')[:1500]}".lower()
    return any(s in blob for s in signals)


def is_match(j: JobPosting, cfg) -> bool:
    """Cheap relevance used only for tier promotion: intern signal + role keyword in title."""
    t = j.title.lower()
    return (any(s in t for s in cfg.filters.intern_signals)
            and any(k in t for kws in cfg.roles.values() for k in kws))


class ATSCollector(Collector):
    name = "ats"

    def collect(self, cfg, db) -> list[JobPosting]:
        sc = cfg.source("ats")
        client = get_client(cfg.http)
        slug_index.load_seeds(db, cfg.seed_slugs)
        due = slug_index.due_slugs(db, sc)
        budget = float(sc["time_budget_seconds"])
        prefilter = bool(sc.get("prefilter_intern", True))
        t0 = time.monotonic()
        out: list[JobPosting] = []
        polled = 0
        for row in due:
            if time.monotonic() - t0 > budget:
                log.warning("ats: time budget hit after %d/%d slugs", polled, len(due))
                break
            reader = READERS.get(row["ats"])
            if reader is None:
                continue
            polled += 1
            try:
                jobs = reader(client, row["slug"])
            except NotFound:
                slug_index.record_failure(db, row, True, sc)
                continue
            except (httpx.HTTPError, ValueError, KeyError) as e:
                log.info("ats: %s/%s failed: %s", row["ats"], row["slug"], e)
                slug_index.record_failure(db, row, False, sc)
                continue
            matched = any(is_match(j, cfg) for j in jobs)
            slug_index.record_success(db, row, len(jobs), matched, sc)
            out.extend(j for j in jobs
                       if not prefilter or is_intern_like(j, cfg.filters.intern_signals))
        db.commit()
        log.info("ats: polled %d of %d due slugs, kept %d postings", polled, len(due), len(out))
        return out
