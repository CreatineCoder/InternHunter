"""Consulting career/deadline page change detection. Events bypass scoring entirely."""
from __future__ import annotations

import difflib
import hashlib
import logging
import re

from bs4 import BeautifulSoup

from .. import db as dbm
from ..http import get_client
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


def check(cfg, conn, persist: bool = True) -> tuple[list[WatcherEvent], dict]:
    """Returns (events, errors). First sighting of a page is a baseline, not an event."""
    client = get_client(cfg.http)
    events: list[WatcherEvent] = []
    errors: dict[str, str] = {}
    for w in cfg.watchers:
        try:
            r = client.get(w.url, headers=WATCHER_HEADERS)
            r.raise_for_status()
        except Exception as e:  # one dead page never stops the others
            errors[w.label] = f"{type(e).__name__}: {e}"[:200]
            log.warning("watcher %s failed: %s", w.label, e)
            continue
        text = normalize_text(r.text)
        h = content_hash(text)
        prev = dbm.get_watcher(conn, w.url)
        if prev and prev["content_hash"] != h:
            events.append(WatcherEvent(url=w.url, label=w.label, content_hash=h,
                                       changed_at=utcnow(),
                                       diff_summary=diff_summary(prev["content_text"] or "",
                                                                 text)))
        if persist:
            dbm.set_watcher(conn, w.url, h, text)
    if persist:
        conn.commit()
    return events, errors
