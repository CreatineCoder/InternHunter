"""Internshala category listing pages. Plain HTML, no WAF. Listing pages only
(robots.txt disallows query strings and /internship/details/, which we never touch)."""
from __future__ import annotations

import logging
import re
from datetime import timedelta

from bs4 import BeautifulSoup

from ..http import get_client
from ..models import JobPosting, utcnow
from .base import Collector

log = logging.getLogger(__name__)

# ---- endpoints / selectors ----
BASE = "https://internshala.com"
LIST_URL = BASE + "/internships/{category}-internship/"
PAGE_URL = BASE + "/internships/{category}-internship/page-{page}/"
SEL_CARD = "div.individual_internship"
SEL_TITLE = "a.job-title-href"
SEL_COMPANY = "p.company-name"
SEL_LOCATIONS = "div.locations a"
SEL_STIPEND = "span.stipend"
SEL_ABOUT = "div.about_job .text"
SEL_SKILLS = "div.job_skill"
SEL_AGE = "div.detail-row-2 .color-labels span"

AGE_RE = re.compile(r"(\d+|a|an|few)\s+(hour|day|week|month)s?\s+ago", re.IGNORECASE)


def parse_age(s: str | None):
    if not s:
        return None
    s = s.lower()
    if "today" in s or "just now" in s or "hour" in s and "ago" in s and "day" not in s:
        return utcnow()
    m = AGE_RE.search(s)
    if not m:
        return None
    n = m.group(1)
    n = 1 if n in ("a", "an") else 3 if n == "few" else int(n)
    days = {"hour": 0, "day": 1, "week": 7, "month": 30}[m.group(2)] * n
    return utcnow() - timedelta(days=days)


def parse_listing(html: str) -> list[JobPosting]:
    soup = BeautifulSoup(html, "lxml")
    out: list[JobPosting] = []
    for c in soup.select(SEL_CARD):
        iid = c.get("internshipid")
        a = c.select_one(SEL_TITLE)
        if not iid or not a:
            continue  # ad / promo card
        locs = [x.get_text(strip=True) for x in c.select(SEL_LOCATIONS)]
        loc = ", ".join(locs) or None
        remote = bool(loc) and bool(re.search(r"work from home|remote", loc, re.IGNORECASE))
        comp = c.select_one(SEL_COMPANY)
        stip = c.select_one(SEL_STIPEND)
        about = c.select_one(SEL_ABOUT)
        skills = [x.get_text(strip=True) for x in c.select(SEL_SKILLS)]
        title = a.get_text(strip=True)
        if "intern" not in title.lower():
            title = f"{title} Internship"  # Internshala titles omit the word; it's implied
        url = BASE + (c.get("data-href") or a.get("href"))
        desc = " ".join(x for x in [about.get_text(" ", strip=True) if about else "",
                                    ("Skills: " + ", ".join(skills)) if skills else ""] if x)
        out.append(JobPosting(
            id=JobPosting.make_id("internshala", iid), source="internshala", source_id=iid,
            title=title, company=comp.get_text(strip=True) if comp else "",
            location=loc, is_remote=remote, url=url, apply_url=url, description=desc or None,
            posted_at=parse_age((c.select_one(SEL_AGE) or BeautifulSoup("", "lxml")).get_text()),
            stipend_text=stip.get_text(" ", strip=True) if stip else None))
    return out


class InternshalaCollector(Collector):
    name = "internshala"

    def collect(self, cfg, db) -> list[JobPosting]:
        sc = cfg.source("internshala")
        client = get_client(cfg.http)
        seen: dict[str, JobPosting] = {}
        for cat in sc["categories"]:
            for page in range(1, int(sc["max_pages"]) + 1):
                url = LIST_URL.format(category=cat) if page == 1 else \
                    PAGE_URL.format(category=cat, page=page)
                r = client.get(url)
                if r.status_code == 404:
                    log.warning("internshala: 404 %s", url)
                    break
                r.raise_for_status()
                jobs = parse_listing(r.text)
                new = [j for j in jobs if j.id not in seen]
                for j in new:
                    seen[j.id] = j
                if not new:
                    break
        return list(seen.values())
