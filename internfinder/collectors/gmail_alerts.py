"""Job-alert emails via the Gmail API (read-only scope). The zero-risk LinkedIn channel;
also catches Naukri / Foundit / Instahyre alerts. Never modifies the mailbox: processed
message ids live in SQLite.

Credentials come from env: GMAIL_CLIENT_ID, GMAIL_CLIENT_SECRET, GMAIL_REFRESH_TOKEN.
Absent -> log and skip.
"""
from __future__ import annotations

import base64
import logging
import os
import re

from bs4 import BeautifulSoup

from .. import db as dbm
from ..models import JobPosting
from .base import Collector

log = logging.getLogger(__name__)

SCOPES = ["https://www.googleapis.com/auth/gmail.readonly"]
TOKEN_URI = "https://oauth2.googleapis.com/token"
ENV_VARS = ("GMAIL_CLIENT_ID", "GMAIL_CLIENT_SECRET", "GMAIL_REFRESH_TOKEN")

# ---- per-sender link patterns (these rot; fix them here) ----
# (source, compiled pattern with group 'id', canonical url template)
LINK_PATTERNS = [
    ("linkedin", re.compile(r"linkedin\.com/(?:comm/)?jobs/view/(?P<id>\d+)"),
     "https://www.linkedin.com/jobs/view/{id}/"),
    ("naukri", re.compile(r"naukri\.com/job-listings-[\w-]*?-(?P<id>\d{6,})"),
     None),
    ("foundit", re.compile(r"foundit\.in/job/[\w-]*?-(?P<id>\d{5,})"), None),
    ("instahyre", re.compile(r"instahyre\.com/job-(?P<id>\d+)"), None),
]
GENERIC_TEXT = re.compile(r"^(view job|apply( now)?|see (all )?jobs?|easy apply|view|"
                          r"actively recruiting|promoted|new|be an early applicant|"
                          r"\d+ (company )?alumni|\d+ connections?.*)$", re.IGNORECASE)
SEP = re.compile(r"\s*[·•|]\s*")


def credentials_present() -> bool:
    return all(os.environ.get(k) for k in ENV_VARS)


def _lines(el) -> list[str]:
    return [t.strip() for t in el.get_text("\n").split("\n") if t.strip()]


def parse_alert_html(html: str, message_id: str = "") -> list[JobPosting]:
    """Extract job cards. Groups every <a> pointing at the same job id; the first
    non-generic line is the title, the next line(s) give company and location."""
    # html.parser keeps <table> nested inside <a> (lxml hoists it out, losing the card text)
    soup = BeautifulSoup(html, "html.parser")
    cards: dict[tuple[str, str], dict] = {}
    for a in soup.find_all("a", href=True):
        href = a["href"]
        for src, pat, tmpl in LINK_PATTERNS:
            m = pat.search(href)
            if not m:
                continue
            key = (src, m.group("id"))
            card = cards.setdefault(key, {"lines": [], "url": tmpl.format(id=m.group("id"))
                                          if tmpl else href.split("?", 1)[0]})
            for ln in _lines(a):
                if not GENERIC_TEXT.match(ln) and ln not in card["lines"]:
                    card["lines"].append(ln)
            break
    out = []
    for (src, sid), card in cards.items():
        lines = card["lines"]
        if not lines:
            continue
        title, rest = lines[0], lines[1:]
        company = location = None
        if rest:
            parts = SEP.split(rest[0])
            if len(parts) >= 2:
                company, location = parts[0], " ".join(parts[1:])
            else:
                company = parts[0]
                location = rest[1] if len(rest) > 1 else None
        out.append(JobPosting(
            id=JobPosting.make_id(src, sid), source=src, source_id=sid, title=title,
            company=company or "", location=location,
            is_remote=bool(location and "remote" in location.lower()), url=card["url"],
            apply_url=None, description=f"via email alert {message_id}".strip()))
    return out


def _body_html(payload: dict) -> str:
    parts = [payload]
    html, text = [], []
    while parts:
        p = parts.pop()
        parts.extend(p.get("parts") or [])
        data = (p.get("body") or {}).get("data")
        if not data:
            continue
        raw = base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode("utf-8", "replace")
        if p.get("mimeType") == "text/html":
            html.append(raw)
        elif p.get("mimeType") == "text/plain":
            text.append(raw)
    if html:
        return "\n".join(html)
    # plain-text fallback: turn bare URLs into anchors with the preceding line as text
    out = []
    for blob in text:
        prev = ""
        for ln in blob.splitlines():
            u = re.search(r"https?://\S+", ln)
            if u:
                out.append(f'<a href="{u.group(0)}">{prev}</a>')
            elif ln.strip():
                prev = ln.strip()
    return "\n".join(out)


def build_service():
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build

    creds = Credentials(None, refresh_token=os.environ["GMAIL_REFRESH_TOKEN"],
                        client_id=os.environ["GMAIL_CLIENT_ID"],
                        client_secret=os.environ["GMAIL_CLIENT_SECRET"],
                        token_uri=TOKEN_URI, scopes=SCOPES)
    return build("gmail", "v1", credentials=creds, cache_discovery=False)


class GmailAlertsCollector(Collector):
    name = "gmail_alerts"

    def __init__(self, service=None):
        self._service = service

    def collect(self, cfg, db) -> list[JobPosting]:
        sc = cfg.source("gmail_alerts")
        if self._service is None and not credentials_present():
            log.warning("gmail_alerts: credentials absent (%s); skipping", ", ".join(ENV_VARS))
            return []
        svc = self._service or build_service()
        resp = svc.users().messages().list(userId="me", q=f"label:{sc['label']}",
                                           maxResults=int(sc["max_messages"])).execute()
        ids = [m["id"] for m in resp.get("messages") or []]
        todo = [i for i in ids if i not in dbm.gmail_seen(db, ids)]
        out: dict[str, JobPosting] = {}
        for mid in todo:
            msg = svc.users().messages().get(userId="me", id=mid, format="full").execute()
            for j in parse_alert_html(_body_html(msg.get("payload") or {}), mid):
                out.setdefault(j.id, j)
        self.processed_ids = todo  # pipeline marks these after a successful (non-dry) run
        return list(out.values())
