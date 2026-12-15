"""Consulting career/deadline page change detection. Events bypass scoring entirely."""
from __future__ import annotations

import difflib
import hashlib
import logging
import re
from concurrent.futures import ThreadPoolExecutor

import httpx
from bs4 import BeautifulSoup

from .. import db as dbm
from ..models import WatcherEvent, utcnow

log = logging.getLogger(__name__)

# Watchers identify themselves honestly (several firm sites refuse a browser-like UA from a
# non-browser client but accept an identified bot). We never retry around a refusal.
WATCHER_HEADERS = {"User-Agent": "internfinder/0.1 (personal job-alert bot; single user)"}

STRIP_TAGS = ["script", "style", "noscript", "svg", "iframe", "template", "head", "meta",
              "link", "input", "button", "form"]
VOLATILE = [
    re.compile(r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(:\d{2})?(\.\d+)?(Z|[+-]\d{2}:?\d{2})?\b"),
    re.compile(r"\b\d{1,2}:\d{2}(:\d{2})?\s*(am|pm)?\b", re.IGNORECASE),       # clock times
    re.compile(r"\b[a-f0-9]{24,}\b", re.IGNORECASE),                           # hashes / ids
    re.compile(r"\b[A-Za-z0-9_-]{32,}\b"),                            # csrf-ish tokens
    re.compile(r"(csrf|nonce|token)\S*", re.IGNORECASE),
    re.compile(r"©\s*\d{4}"),
]


def normalize_text(html: str) -> str:
    soup = BeautifulSoup(html, "lxml")
    for t in soup(STRIP_TAGS):
        t.decompose()
    lines = []
    for ln in soup.get_text("\n").split("\n"):
        ln = re.sub(r"\s+", " ", ln).strip()
        for pat in VOLATILE:
            ln = pat.sub("", ln).strip()
        if len(ln) > 1:
            lines.append(ln)
    return "\n".join(lines)


def content_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def diff_summary(old: str, new: str, max_lines: int = 6) -> str:
    added, removed = [], []
    for ln in difflib.unified_diff(old.splitlines(), new.splitlines(), lineterm="", n=0):
        if ln.startswith("+") and not ln.startswith("+++"):
            added.append(ln[1:])
        elif ln.startswith("-") and not ln.startswith("---"):
            removed.append(ln[1:])
    bits = [f"+ {x[:140]}" for x in added[:max_lines]]
    bits += [f"- {x[:140]}" for x in removed[: max(0, max_lines - len(bits))]]
    head = f"{len(added)} line(s) added, {len(removed)} removed"
    return head + ("\n" + "\n".join(bits) if bits else "")


# A page change becomes an event only if a changed line mentions hiring. Corporate careers
# pages churn constantly (rotating stories, job counts); without this, 140 watched pages would
# mean dozens of meaningless alerts per run.
HIRING = re.compile(
    r"\binterns?(hips?)?\b|\bstudents?\b|\bcampus\b|\bgraduates?\b|early[- ]careers?|"
    r"\bsummer\b|\bapply\b|\bapplications?\b|\bdeadline|\bopen(s|ed|ing)?\b|"
    r"\brecruit|\bhiring\b|\bfreshers?\b|\b20(27|28)\b|\bassociate\b|\banalyst\b|"
    r"\bprogram(me)?s?\b|\bvacanc", re.IGNORECASE)
WORKERS = 10          # different hosts, so parallel fetches stay polite per host
TIMEOUT = 15          # seconds; no retries: a refusal or a slow page is just reported


def relevant_change(old: str, new: str) -> bool:
    for ln in difflib.unified_diff(old.splitlines(), new.splitlines(), lineterm="", n=0):
        if ln[:1] in "+-" and not ln.startswith(("+++", "---")) and HIRING.search(ln):
            return True
    return False


def _fetch(client: httpx.Client, url: str) -> tuple[str | None, str | None]:
    try:
        r = client.get(url)
        r.raise_for_status()
        return r.text, None
    except Exception as e:  # one dead page never stops the others
        return None, f"{type(e).__name__}: {e}"[:200]


def check(cfg, conn, persist: bool = True) -> tuple[list[WatcherEvent], dict]:
    """Returns (events, errors). First sighting of a page is a baseline, not an event.
    Pages are fetched in parallel; all database work stays on this thread."""
    events: list[WatcherEvent] = []
    errors: dict[str, str] = {}
    specs = list(cfg.watchers)
    with httpx.Client(headers=WATCHER_HEADERS, timeout=TIMEOUT, follow_redirects=True) as c,             ThreadPoolExecutor(WORKERS) as ex:
        fetched = list(ex.map(lambda w: _fetch(c, w.url), specs))
    silent = 0
    for w, (html, err) in zip(specs, fetched, strict=True):
        if err:
            errors[w.label] = err
            log.warning("watcher %s failed: %s", w.label, err)
            continue
        text = normalize_text(html)
        h = content_hash(text)
        prev = dbm.get_watcher(conn, w.url)
        if prev and prev["content_hash"] != h:
            old = prev["content_text"] or ""
            if relevant_change(old, text):
                events.append(WatcherEvent(url=w.url, label=w.label, content_hash=h,
                                           changed_at=utcnow(),
                                           diff_summary=diff_summary(old, text)))
            else:
                silent += 1
        if persist:
            dbm.set_watcher(conn, w.url, h, text)
    if persist:
        conn.commit()
    log.info("watchers: %d pages, %d events, %d non-hiring changes ignored, %d failed",
             len(specs), len(events), silent, len(errors))
    return events, errors
