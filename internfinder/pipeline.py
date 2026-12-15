"""Orchestrator: collect -> normalize -> dedupe -> filter -> score -> store -> digest."""
from __future__ import annotations

import argparse
import importlib
import logging
import sqlite3
import sys
import time
import traceback
from pathlib import Path

from . import db as dbm
from .collectors import watchers as watchers_mod
from .config import Config, load_config
from .delivery import digest as digest_mod
from .delivery import email_sender, telegram_sender
from .discovery import harvester
from .models import JobPosting, utcnow
from .processing import process

log = logging.getLogger("internfinder")

# name -> "module:Class". Collectors import lazily so one broken module can't kill the run.
COLLECTORS: dict[str, str] = {
    "unstop": "internfinder.collectors.unstop:UnstopCollector",
    "yc": "internfinder.collectors.yc:YCCollector",
    "ats": "internfinder.collectors.ats:ATSCollector",
    "linkedin_guest": "internfinder.collectors.linkedin_guest:LinkedInGuestCollector",
    "internshala": "internfinder.collectors.internshala:InternshalaCollector",
    "gmail_alerts": "internfinder.collectors.gmail_alerts:GmailAlertsCollector",
}
ALL_SOURCES = [*COLLECTORS, "watchers"]


def run_collectors(cfg: Config, conn, only: str | None, counts: dict, errors: dict,
                   gmail_ids: list[str]) -> list[JobPosting]:
    out: list[JobPosting] = []
    for name, target in COLLECTORS.items():
        if only and name != only:
            continue
        if not only and not cfg.enabled(name):
            continue
        t0 = time.monotonic()
        try:
            mod, cls = target.split(":")
            collector = getattr(importlib.import_module(mod), cls)()
            jobs = collector.collect(cfg, conn)
            counts[name] = len(jobs)
            out.extend(jobs)
            gmail_ids.extend(getattr(collector, "processed_ids", []) or [])
            log.info("collector %s -> %d postings in %.0fs", name, len(jobs),
                     time.monotonic() - t0)
        except Exception as e:  # failure isolation: a dead source never stops a run
            counts[name] = 0
            errors[name] = f"{type(e).__name__}: {e}"[:500]
            log.error("collector %s failed: %s\n%s", name, e, traceback.format_exc())
    return out


def hot_companies(conn: sqlite3.Connection) -> set[str]:
    """Companies whose ATS board is in the hot tier: their slugs + known normalized names."""
    slugs = {r["slug"] for r in conn.execute(
        "SELECT slug FROM known_slugs WHERE poll_tier='hot' AND retired=0")}
    names = set(slugs)
    if slugs:
        q = (f"SELECT DISTINCT company_norm FROM jobs WHERE company_slug IN "
             f"({','.join('?' * len(slugs))}) AND company_norm IS NOT NULL")
        names.update(r[0] for r in conn.execute(q, list(slugs)))
    return names


def _open(cfg: Config, dry_run: bool) -> sqlite3.Connection:
    """Dry runs work on an in-memory copy so nothing (not even slug tiers) is written."""
    disk = dbm.connect(cfg.data_dir / "state.db")
    dbm.init_db(disk)
    if not dry_run:
        return disk
    mem = dbm.connect(":memory:")
    disk.backup(mem)
    disk.close()
    return mem


def deliver(d: digest_mod.Digest, cfg: Config, errors: dict) -> list[str]:
    sent = []
    dv = cfg.delivery
    if dv.email_enabled:
        try:
            if email_sender.send(d, dv.smtp_host, dv.smtp_port):
                sent.append("email")
        except Exception as e:
            errors["delivery:email"] = f"{type(e).__name__}: {e}"[:300]
            log.error("email delivery failed: %s", e)
    if dv.telegram_enabled:
        try:
            if telegram_sender.send(d):
                sent.append("telegram")
        except Exception as e:
            errors["delivery:telegram"] = f"{type(e).__name__}: {e}"[:300]
            log.error("telegram delivery failed: %s", e)
    return sent


def run(cfg: Config, dry_run: bool = False, only: str | None = None,
        send: bool = True) -> dict:
    t0 = time.monotonic()
    conn = _open(cfg, dry_run)
    run_id = dbm.start_run(conn, dry_run)
    now = utcnow()
    counts: dict = {}
    errors: dict = {}
    gmail_ids: list[str] = []

    jobs = run_collectors(cfg, conn, only, counts, errors, gmail_ids)
    for j in jobs:
        j.first_seen_at = now
    counts["collected"] = len(jobs)

    events = []
    if (only == "watchers") or (not only and cfg.enabled("watchers")):
        try:
            events, werr = watchers_mod.check(cfg, conn, persist=True)
            counts["watcher_events"] = len(events)
            if werr:  # one summary line, not one error per dead page
                counts["watcher_failed"] = len(werr)
                errors["watchers"] = (f"{len(werr)}/{len(cfg.watchers)} pages failed: "
                                      + ", ".join(sorted(werr)))[:500]
        except Exception as e:
            errors["watchers"] = f"{type(e).__name__}: {e}"[:300]

    existing = dbm.existing_job_ids(conn, {j.id for j in jobs}) | dbm.applied_ids(conn)
    history = dbm.recent_jobs(conn, cfg.delivery.history_days)
    res = process(jobs, cfg, now, existing_ids=existing, history=history,
                  hot_companies=hot_companies(conn))
    counts.update(merged_away=res.merged_away, already_seen=res.already_seen,
                  rejected=len(res.rejected), survivors=len(res.ranked))

    # store only what must never be re-delivered: the survivors, plus every raw id folded into
    # them so later runs recognise all members of a merged group. Rejected postings are NOT
    # stored: if seen again they are simply re-filtered (and re-rejected) in milliseconds.
    # This keeps the committed state.db at a few MB instead of growing ~5k rows per run.
    keep_ids = {i for j in res.ranked for i in (j.merged_ids or [j.id])}
    counts["inserted"] = dbm.insert_jobs(
        conn, [*res.ranked, *(j for j in jobs if j.id in keep_ids)])
    counts["new_slugs"] = len(harvester.harvest(conn, jobs))
    dbm.mark_gmail(conn, gmail_ids)
    conn.commit()

    d = digest_mod.build(res.ranked, events, cfg.weights, cfg.delivery.borderline_cap, now,
                         stats={k: v for k, v in counts.items()})
    counts.update(top=len(d.top), borderline=len(d.borderline))
    text = digest_mod.to_text(d)
    if dry_run:
        print(text)
    else:
        out = Path(cfg.data_dir) / "last_digest.txt"
        out.write_text(text, encoding="utf-8")
        if send and not d.empty:
            counts["sent"] = ",".join(deliver(d, cfg, errors)) or "none"
    counts["seconds"] = int(time.monotonic() - t0)
    dbm.finish_run(conn, run_id, counts, errors)
    if not dry_run:
        dbm.compact(conn)
    if dry_run:  # the run log is the one thing a dry run records on disk
        disk = dbm.connect(cfg.data_dir / "state.db")
        rid = dbm.start_run(disk, True)
        dbm.finish_run(disk, rid, counts, errors)
        disk.close()
    summary = (f"run {run_id}{' (dry)' if dry_run else ''}: "
               + " ".join(f"{k}={v}" for k, v in counts.items())
               + (f" errors={sorted(errors)}" if errors else ""))
    print(summary)
    conn.close()
    return {"run_id": run_id, "counts": counts, "errors": errors, "digest": d}


def load_dotenv(path: Path) -> None:
    """Minimal .env reader for local runs (no new dependency). Real env vars win."""
    import os
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        if v.strip() and not os.environ.get(k.strip()):
            os.environ[k.strip()] = v.strip().strip('"').strip("'")


def main(argv: list[str] | None = None) -> int:
    load_dotenv(Path(__file__).resolve().parent.parent / ".env")
    p = argparse.ArgumentParser(prog="internfinder")
    p.add_argument("--init-db", action="store_true", help="create data/state.db and exit")
    p.add_argument("--dry-run", action="store_true",
                   help="collect and score, write nothing, print digest to stdout")
    p.add_argument("--only", help=f"run a single source, ignoring enabled flags: {ALL_SOURCES}")
    p.add_argument("--no-send", action="store_true", help="store state but do not deliver")
    p.add_argument("-v", "--verbose", action="store_true")
    a = p.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    for noisy in ("httpx", "httpcore", "googleapiclient"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    cfg = load_config()
    if a.init_db:
        conn = dbm.connect(cfg.data_dir / "state.db")
        dbm.init_db(conn)
        print("initialized", cfg.data_dir / "state.db", sorted(dbm.table_names(conn)))
        return 0
    if a.only and a.only not in ALL_SOURCES:
        print(f"unknown source {a.only!r}; known: {ALL_SOURCES}", file=sys.stderr)
        return 2
    run(cfg, dry_run=a.dry_run, only=a.only, send=not a.no_send)
    return 0


if __name__ == "__main__":
    sys.exit(main())
