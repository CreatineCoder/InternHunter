"""Find each consulting firm's careers / students page and write config/watchers.yaml.

    python scripts/discover_watchers.py            # all firms in config/consulting_firms.yaml
    python scripts/discover_watchers.py --dry-run  # print results, write nothing

Rules (same as the rest of the project): an honest bot User-Agent, robots.txt respected, one
request per page, no retries, no header tricks. A firm whose site refuses us is listed as
"check by hand" in the generated file, never worked around.
"""
from __future__ import annotations

import argparse
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urljoin, urlparse
from urllib.robotparser import RobotFileParser

import httpx
import yaml
from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from internfinder.collectors.watchers import WATCHER_HEADERS, normalize_text

UA = WATCHER_HEADERS["User-Agent"]
FIRMS = ROOT / "config" / "consulting_firms.yaml"
OUT = ROOT / "config" / "watchers.yaml"

CAREER = re.compile(r"careers?\b|join[-_ ]?us|work[-_ ]with[-_ ]us|\bjobs\b|vacanc", re.IGNORECASE)
STUDENT = re.compile(r"\bstudents?\b|\bcampus\b|\binterns?(hips?)?\b|\bgraduates?\b|"
                     r"early[-_ ]careers?|\bfreshers?\b|entry[-_ ]level", re.IGNORECASE)
# article-like paths: news, insights, case studies... never a careers page
ARTICLE = re.compile(r"/(insights?|news(room)?|blogs?|case[-_]?stud(y|ies)|casestudies|"
                     r"our[-_]ideas|projects?|reports?|services|industries|knowledge|"
                     r"success[-_]stories|client[-_]success|podcasts?|rationale|press|"
                     r"publications?|research|articles?|events?|media|d/sectors|"
                     r"what[-_]we[-_]do|techila|our[-_]global[-_]presence|linkedin[-_]news|event|contact)(/|$)", re.IGNORECASE)
PAGE_WORDS = re.compile(r"\bcareers?\b|\bjobs?\b|\bapply\b|\bvacanc|\bopenings?\b|"
                        r"\binterns?(hips?)?\b|\bjoin\b", re.IGNORECASE)
CHALLENGE = re.compile(r"perfdrive|captcha|challenge|validate\.|cloudflare|incapsula|akamai", re.IGNORECASE)
FALLBACK_PATHS = ["/careers", "/careers/", "/career", "/en/careers", "/join-us", "/about/careers"]
INDIA = re.compile(r"\bindia\b|/in/|/in-en|en[-_]in\b|/en-in", re.IGNORECASE)
BAD = re.compile(r"\.(pdf|jpg|png|zip)$|mailto:|tel:|javascript:|linkedin\.com|facebook\.com|"
                 r"twitter\.com|x\.com/|instagram\.com|youtube\.com|glassdoor", re.IGNORECASE)
MIN_TEXT = 300


@dataclass
class Result:
    name: str
    group: str
    status: str                 # ok | blocked | robots | no_page | error
    url: str | None = None
    detail: str = ""
    tried: list[str] = field(default_factory=list)


def same_site(url: str, domain: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    base = domain.lower().removeprefix("www.")
    return host == base or host.endswith("." + base)


class Fetcher:
    def __init__(self):
        self.client = httpx.Client(headers={"User-Agent": UA}, timeout=15,
                                   follow_redirects=True)
        self.robots: dict[str, RobotFileParser | None] = {}

    def allowed(self, url: str) -> bool:
        p = urlparse(url)
        key = f"{p.scheme}://{p.netloc}"
        if key not in self.robots:
            rp = RobotFileParser()
            try:
                r = self.client.get(key + "/robots.txt")
                if r.status_code >= 400:
                    rp = None  # no robots.txt (or refused): treat as allowed
                else:
                    rp.parse(r.text.splitlines())
            except httpx.HTTPError:
                rp = None
            self.robots[key] = rp
        rp = self.robots[key]
        return True if rp is None else rp.can_fetch(UA, url)

    def get(self, url: str) -> httpx.Response:
        return self.client.get(url)


def score_link(href: str, text: str) -> int:
    u = urlparse(href)
    path = u.path
    careers_host = bool(re.match(r"(careers?|jobs)\.", u.hostname or ""))
    if ARTICLE.search(path) or (path in ("", "/") and not careers_host):
        return 0
    if careers_host:
        path = f"/careers{path}"
    text = text if len(text) <= 40 else ""  # long anchor text = article teaser, ignore
    blob = f"{path} {text}"
    s = 0
    if CAREER.search(blob):
        s += 2
    if STUDENT.search(blob):
        s += 3
    if INDIA.search(blob):
        s += 2
    return s if (CAREER.search(blob) or STUDENT.search(blob)) else 0


def candidates(html: str, base_url: str, domain: str) -> list[str]:
    soup = BeautifulSoup(html, "lxml")
    seen: dict[str, int] = {}
    for a in soup.find_all("a", href=True):
        href = urljoin(base_url, a["href"].strip()).split("#")[0]
        if BAD.search(href) or not href.startswith("http") or not same_site(href, domain):
            continue
        s = score_link(href, a.get_text(" ", strip=True))
        if s:
            seen[href] = max(seen.get(href, 0), s)
    return [u for u, _ in sorted(seen.items(), key=lambda kv: (-kv[1], len(kv[0])))]


def careerish_url(url: str) -> bool:
    p = urlparse(url)
    where = f"{p.hostname or ''}{p.path}"
    return bool(CAREER.search(where) or STUDENT.search(where)) and not ARTICLE.search(p.path)


def good_page(r: httpx.Response, domain: str, require_url: bool = True) -> bool:
    if r.status_code != 200 or not same_site(str(r.url), domain):
        return False
    if require_url and not careerish_url(str(r.url)):
        return False
    text = normalize_text(r.text)
    return len(text) >= MIN_TEXT and bool(PAGE_WORDS.search(text))


def probe(f: Fetcher, firm: dict) -> Result:
    name, group, domain = firm["name"], firm["group"], firm["domain"]
    start = firm.get("start") or f"https://{domain}/"
    res = Result(name, group, "error")
    if not f.allowed(start):
        res.status, res.detail = "robots", f"robots.txt disallows {start}"
        return res
    try:
        r = f.get(start)
    except httpx.HTTPError as e:
        res.detail = f"{type(e).__name__}"
        return res
    res.tried.append(start)
    if r.status_code in (401, 403, 406, 429, 451):
        res.status, res.detail = "blocked", f"HTTP {r.status_code}"
        return res
    if r.status_code >= 400:
        res.detail = f"HTTP {r.status_code} on {start}"
        return res
    final = str(r.url)
    if not same_site(final, domain):
        host = urlparse(final).hostname or ""
        if CHALLENGE.search(host):  # bot-check page: that's a refusal, never worked around
            res.status, res.detail = "blocked", f"bot check at {host}"
            return res
        domain = host  # the firm rebranded / moved domains: follow it
        res.detail = f"site moved to {host}"
    # a start page that is already a careers page is a fine watch target by itself
    start_is_career = bool(firm.get("start")) or bool(
        CAREER.search(urlparse(final).path) or STUDENT.search(urlparse(final).path))
    links = candidates(r.text, final, domain)
    for url in links[:4]:
        if not f.allowed(url):
            continue
        try:
            rr = f.get(url)
        except httpx.HTTPError:
            continue
        res.tried.append(url)
        if good_page(rr, domain):
            res.status, res.url = "ok", str(rr.url)
            return res
    if start_is_career and good_page(r, domain, require_url=not firm.get("start")):
        res.status, res.url = "ok", final
        return res
    for path in FALLBACK_PATHS:  # common careers URLs when the homepage doesn't link one
        url = f"https://{urlparse(final).netloc}{path}"
        if url in res.tried or not f.allowed(url):
            continue
        try:
            rr = f.get(url)
        except httpx.HTTPError:
            continue
        res.tried.append(url)
        if good_page(rr, domain):
            res.status, res.url = "ok", str(rr.url)
            return res
    res.status = "no_page"
    res.detail = ("careers page found but empty (JavaScript-rendered?)" if links
                  else "no careers link on the homepage")
    return res


HEADER = """\
# GENERATED by scripts/discover_watchers.py from config/consulting_firms.yaml.
# Edit the firm list there and re-run; hand edits here are overwritten.
#
# A content change on a page becomes a "watcher event" in the digest, but only when the
# changed lines mention hiring words (internship, students, campus, apply, deadline, ...).
# The first fetch of a page is a silent baseline.
#
# CHECK BY HAND - these firms' sites refuse automated requests or have no readable careers
# page (JavaScript-only portals). Tier-2 deadlines cluster in December-January.
"""


def write(results: list[Result]) -> None:
    ok = [r for r in results if r.status == "ok"]
    manual = [r for r in results if r.status != "ok"]
    lines = [HEADER]
    for r in sorted(manual, key=lambda r: (r.group, r.name)):
        lines.append(f"#   [{r.group}] {r.name}: {r.status} ({r.detail})")
    lines.append("")
    lines.append("watchers:")
    seen_urls = set()
    for r in sorted(ok, key=lambda r: (r.group, r.name)):
        if r.url in seen_urls:
            continue
        seen_urls.add(r.url)
        lines.append(f"  - label: {yaml.safe_dump(r.name).strip().removesuffix('...').strip()}")
        lines.append(f"    url: {r.url}")
        lines.append(f"    group: {r.group}")
    OUT.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--workers", type=int, default=12)
    a = ap.parse_args()
    firms = yaml.safe_load(FIRMS.read_text(encoding="utf-8"))["firms"]
    f = Fetcher()
    with ThreadPoolExecutor(a.workers) as ex:
        results = list(ex.map(lambda x: probe(f, x), firms))
    by = {}
    for r in results:
        by.setdefault(r.status, []).append(r)
        print(f"{r.status:8} {r.name:45} {r.url or r.detail}")
    print("\n" + ", ".join(f"{k}={len(v)}" for k, v in sorted(by.items())))
    if not a.dry_run:
        write(results)
        print(f"wrote {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
