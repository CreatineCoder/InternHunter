"""Known ATS slugs: seed loading, due-selection by tier, and tier promotion/demotion."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta

from .. import db as dbm
from ..models import utcnow

TIER_ORDER = {"hot": 0, "warm": 1, "cold": 2}


def load_seeds(conn: sqlite3.Connection, seeds: dict[str, list]) -> int:
    """Merge seed file into known_slugs. Idempotent. Seeds are the long tail -> cold."""
    n = 0
    for ats, slugs in seeds.items():
        for s in slugs:
            if dbm.upsert_slug(conn, ats, str(s).strip().lower() if ats != "workday" else str(s),
                               discovered_from="seed", tier="cold"):
                n += 1
    conn.commit()
    return n


def _ts(s: str | None) -> datetime | None:
    return datetime.fromisoformat(s) if s else None


def is_due(row: dict, sc: dict, now: datetime) -> bool:
    last = _ts(row["last_polled_at"])
    if last is None or row["poll_tier"] == "hot":
        return True
    hours = sc["warm_interval_hours"] if row["poll_tier"] == "warm" else sc["cold_interval_hours"]
    # small slack so a 3x/day cron doesn't miss a 24h window by minutes
    return now - last >= timedelta(hours=hours) - timedelta(minutes=30)


def due_slugs(conn: sqlite3.Connection, sc: dict, now: datetime | None = None) -> list[dict]:
    now = now or utcnow()
    rows = [r for r in dbm.all_slugs(conn) if is_due(r, sc, now)]
    # hot first, then never-polled, then the most overdue
    rows.sort(key=lambda r: (TIER_ORDER[r["poll_tier"]], r["last_polled_at"] is not None,
                             r["last_polled_at"] or ""))
    return rows[: int(sc["max_slugs_per_run"])]


def record_success(conn: sqlite3.Connection, row: dict, job_count: int, matched: bool,
                   sc: dict, now: datetime | None = None) -> None:
    now = now or utcnow()
    tier = row["poll_tier"]
    last_match = _ts(row.get("last_match_at"))
    if matched:
        tier, last_match = "hot", now
    elif tier == "hot" and (last_match is None
                            or now - last_match > timedelta(days=sc["hot_window_days"])):
        tier = "warm"
    elif tier == "cold" and row["discovered_from"] != "seed" and job_count > 0:
        tier = "warm"  # recovered from failures
    dbm.update_slug(conn, row["ats"], row["slug"], last_polled_at=now.isoformat(),
                    poll_tier=tier, consecutive_failures=0, consecutive_404s=0,
                    job_count_last_run=job_count,
                    last_match_at=last_match.isoformat() if last_match else None)


def record_failure(conn: sqlite3.Connection, row: dict, is_404: bool, sc: dict,
                   now: datetime | None = None) -> None:
    now = now or utcnow()
    fails = row["consecutive_failures"] + 1
    n404 = row["consecutive_404s"] + 1 if is_404 else 0
    fields = dict(last_polled_at=now.isoformat(), consecutive_failures=fails,
                  consecutive_404s=n404, job_count_last_run=0)
    if fails >= 3:
        fields["poll_tier"] = "cold"
    if n404 >= int(sc["retire_after_404s"]):
        fields["retired"] = 1
    dbm.update_slug(conn, row["ats"], row["slug"], **fields)
