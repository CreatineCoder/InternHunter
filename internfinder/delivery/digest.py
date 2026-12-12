"""Digest: Top / Borderline / Watcher events. Only items first seen in this run."""
from __future__ import annotations

import html
from dataclasses import dataclass, field
from datetime import datetime

from ..config import WeightsConfig
from ..models import JobPosting, WatcherEvent


@dataclass
class Digest:
    top: list[JobPosting]
    borderline: list[JobPosting]
    events: list[WatcherEvent]
    generated_at: datetime
    stats: dict = field(default_factory=dict)

    @property
    def empty(self) -> bool:
        return not (self.top or self.borderline or self.events)

    @property
    def subject(self) -> str:
        return (f"Internships: {len(self.top)} top, {len(self.borderline)} borderline"
                + (f", {len(self.events)} watcher event(s)" if self.events else "")
                + f" — {self.generated_at:%d %b %H:%M} UTC")


def build(ranked: list[JobPosting], events: list[WatcherEvent], w: WeightsConfig,
          borderline_cap: int, now: datetime, stats: dict | None = None) -> Digest:
    lo, hi = w.digest_borderline_range
    top = [j for j in ranked if (j.score or 0) >= w.digest_top_threshold]
    border = [j for j in ranked if lo <= (j.score or 0) <= hi][:borderline_cap]
    return Digest(top=top, borderline=border, events=events, generated_at=now,
                  stats=stats or {})


def age(j: JobPosting, now: datetime) -> str:
    if not j.posted_at:
        return "age unknown"
    h = (now - j.posted_at).total_seconds() / 3600
    return f"{int(h)}h ago" if h < 48 else f"{int(h // 24)}d ago"


def best_url(j: JobPosting) -> str:
    return j.apply_url if j.direct_ats_link and j.apply_url else (j.url or j.apply_url or "")


def _item_text(j: JobPosting, now: datetime) -> str:
    extra = " · ".join(x for x in (j.stipend_text, j.eligibility_text and
                                   j.eligibility_text[:90]) if x)
    return (f"[{j.score}] {j.title} — {j.company}\n"
            f"    {j.location or 'location n/a'} · {age(j, now)} · {j.source}"
            + (f" · {extra}" if extra else "") + "\n"
            f"    why: {'; '.join(j.score_reasons)}\n"
            f"    {best_url(j)}")


def to_text(d: Digest) -> str:
    out = [d.subject, ""]
    for name, items in (("TOP", d.top), ("BORDERLINE (semantic escape hatch — tune roles.yaml)",
                                         d.borderline)):
        out.append(f"== {name} ({len(items)}) ==")
        out += [_item_text(j, d.generated_at) for j in items] or ["  (none)"]
        out.append("")
    out.append(f"== WATCHER EVENTS ({len(d.events)}) ==")
    for e in d.events:
        out.append(f"* {e.label} changed — {e.url}\n    " + e.diff_summary.replace("\n", "\n    "))
    if not d.events:
        out.append("  (none)")
    if d.stats:
        out += ["", "run: " + " ".join(f"{k}={v}" for k, v in d.stats.items())]
    return "\n".join(out)


def to_html(d: Digest) -> str:
    esc = html.escape

    def items(js):
        if not js:
            return "<p><i>none</i></p>"
        rows = []
        for j in js:
            rows.append(
                f"<li><b>[{j.score}] <a href=\"{esc(best_url(j))}\">{esc(j.title)}</a></b>"
                f" — {esc(j.company)}<br><small>{esc(j.location or 'location n/a')} · "
                f"{age(j, d.generated_at)} · {esc(j.source)}"
                + (f" · {esc(j.stipend_text)}" if j.stipend_text else "")
                + f"<br>why: {esc('; '.join(j.score_reasons))}</small></li>")
        return "<ol>" + "".join(rows) + "</ol>"

    ev = "".join(f"<li><b><a href=\"{esc(e.url)}\">{esc(e.label)}</a></b> changed"
                 f"<pre>{esc(e.diff_summary)}</pre></li>" for e in d.events) or \
        "<p><i>none</i></p>"
    stats = esc(" ".join(f"{k}={v}" for k, v in d.stats.items()))
    return (f"<h2>Top ({len(d.top)})</h2>{items(d.top)}"
            f"<h2>Borderline ({len(d.borderline)})</h2>{items(d.borderline)}"
            f"<h2>Watcher events ({len(d.events)})</h2><ul>{ev}</ul>"
            f"<p><small>{stats}</small></p>")
