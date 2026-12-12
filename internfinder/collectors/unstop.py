"""Unstop public JSON API. No auth, no browser. robots.txt permits /api/public/."""
from __future__ import annotations

import json
import logging
from datetime import datetime

from bs4 import BeautifulSoup
from dateutil import parser as dparser

from ..http import get_client
from ..models import JobPosting
from .base import Collector

log = logging.getLogger(__name__)

# ---- endpoints (these rot; keep them here) ----
BASE = "https://unstop.com"
BROWSE_URL = f"{BASE}/api/public/opportunity/search-new"
KEYWORD_URL = f"{BASE}/api/get-global-search-data"          # not needed: browse takes searchTerm
DETAIL_URL = f"{BASE}/api/public/competition/{{id}}"
COMPETITION_TYPES = ["competitions", "hackathons"]


def _text(html: str | None) -> str | None:
    if not html:
        return None
    return BeautifulSoup(html, "lxml").get_text(" ", strip=True)


def _parse_dt(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        return dparser.parse(s.replace("GMT", ""))
    except (ValueError, OverflowError):
        return None


def eligibility_text(item: dict) -> str | None:
    """Flatten Unstop's structured eligibility into a readable string. Parse, don't infer."""
    parts: list[str] = []
    filt = [f["name"] for f in item.get("filters") or [] if f.get("type") == "eligible"]
    if filt:
        parts.append("eligible: " + ", ".join(filt))
    raw = (item.get("regnRequirements") or {}).get("eligibility")
    if raw:
        try:
            e = json.loads(raw) if isinstance(raw, str) else raw
        except json.JSONDecodeError:
            e = {}
        if e.get("sector"):
            parts.append("sector: " + ", ".join(map(str, e["sector"])))
        for key, label in (("studentPassoutYearsSelected", "student batches"),
                           ("fresherPassoutYearsSelected", "fresher batches")):
            v = e.get(key)
            if v and v != ["all"]:
                parts.append(f"{label}: " + ", ".join(map(str, v)))
        if e.get("experience") and e["experience"] != ["all"]:
            parts.append("experience: " + ", ".join(map(str, e["experience"])))
    return "; ".join(parts) or None


def stipend_text(item: dict) -> str | None:
    jd = item.get("jobDetail") or {}
    if not jd:
        return None
    if jd.get("paid_unpaid") == "unpaid":
        return "unpaid"
    if jd.get("not_disclosed") or not jd.get("show_salary"):
        return "not disclosed"
    lo, hi = jd.get("min_salary"), jd.get("max_salary")
    per = jd.get("pay_in") or ""
    if lo or hi:
        rng = f"{lo}" if lo == hi or not hi else f"{lo}-{hi}"
        return f"INR {rng} {per}".strip()
    return None


def to_posting(item: dict) -> JobPosting:
    org = item.get("organisation") or {}
    jd = item.get("jobDetail") or {}
    cities = [loc.get("city") for loc in item.get("locations") or [] if loc.get("city")]
    if not cities:
        cities = jd.get("locations") or []
    # `region: online` means the application is online, NOT that the role is remote.
    remote = jd.get("type") in ("wfh", "remote", "work_from_home")
    location = ", ".join(cities) if cities else ("Remote" if remote else None)
    if remote and location and "remote" not in location.lower():
        location += " (Remote)"
    url = item.get("seo_url") or f"{BASE}/{item.get('public_url', '')}"
    exp = jd.get("min_experience")
    desc = _text(item.get("details"))
    if exp:
        desc = f"Minimum experience: {exp} years. " + (desc or "")
    sid = str(item["id"])
    return JobPosting(
        id=JobPosting.make_id("unstop", sid), source="unstop", source_id=sid,
        title=(item.get("title") or "").strip(), company=(org.get("name") or "").strip(),
        company_slug=None, location=location, is_remote=remote, url=url,
        apply_url=url, description=desc,
        posted_at=_parse_dt(item.get("approved_date") or item.get("created_at")),
        stipend_text=stipend_text(item), eligibility_text=eligibility_text(item),
        # registerCount reads 0 when Unstop hides the count; trust it only when shown
        applicant_count=item.get("registerCount")
        if (item.get("opportunity_config") or {}).get("show_registrations_count") else None,
    )


class UnstopCollector(Collector):
    name = "unstop"

    def collect(self, cfg, db) -> list[JobPosting]:
        sc = cfg.source("unstop")
        client = get_client(cfg.http)
        types = list(sc["opportunity_types"])
        if sc.get("include_competitions"):
            types += COMPETITION_TYPES
        terms: list[str | None] = [None] + list(sc.get("keywords") or [])
        seen: dict[str, JobPosting] = {}
        for opp in types:
            for term in terms:
                for page in range(1, int(sc["max_pages"]) + 1):
                    params = {"opportunity": opp, "page": page, "per_page": sc["per_page"],
                              "oppstatus": "open"}
                    if term:
                        params["searchTerm"] = term
                    r = client.get(BROWSE_URL, params=params)
                    r.raise_for_status()
                    data = r.json().get("data") or {}
                    items = data.get("data") or []
                    for it in items:
                        try:
                            p = to_posting(it)
                        except (KeyError, TypeError) as e:
                            log.warning("unstop: skipping malformed item: %s", e)
                            continue
                        seen.setdefault(p.id, p)
                    if not items or page >= int(data.get("last_page") or 0):
                        break
                    # keyword passes are narrow; one page is usually enough
                    if term and page >= 2:
                        break
        return list(seen.values())
