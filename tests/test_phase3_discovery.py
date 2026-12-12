import json
from datetime import timedelta

from internfinder import db as dbm
from internfinder.collectors import ats
from internfinder.collectors.ats import ATSCollector
from internfinder.discovery import harvester, slug_index
from internfinder.models import JobPosting, utcnow

from .conftest import fixture_text


def _job(i, url, apply_url=None, source="unstop"):
    return JobPosting(id=f"{source}:{i}", source=source, source_id=str(i), title="Product Intern",
                      company="Acme", url=url, apply_url=apply_url)


def test_extract_slugs_all_providers():
    text = """
    https://boards.greenhouse.io/razorpay/jobs/123
    https://job-boards.greenhouse.io/cred/jobs/456?gh_src=x
    https://jobs.lever.co/meesho/abc-def/apply
    https://jobs.eu.lever.co/eucorp/xyz
    https://jobs.ashbyhq.com/zepto/uuid
    https://apply.workable.com/acme-india/j/ABC/
    https://jobs.smartrecruiters.com/Swiggy1/7444
    https://walmart.wd5.myworkdayjobs.com/en-US/WalmartExternal/job/Bangalore/Intern_R-1
    https://foo.wd1.myworkdayjobs.com/wday/cxs/foo/FooCareers/jobs
    """
    got = harvester.extract_slugs(text)
    assert {("greenhouse", "razorpay"), ("greenhouse", "cred"), ("lever", "meesho"),
            ("lever", "eucorp"), ("ashby", "zepto"), ("workable", "acme-india"),
            ("smartrecruiters", "swiggy1"),
            ("workday", "walmart.wd5.myworkdayjobs.com|walmart|WalmartExternal"),
            ("workday", "foo.wd1.myworkdayjobs.com|foo|FooCareers")} <= got


def test_extract_ignores_non_slugs():
    assert harvester.extract_slugs("https://boards.greenhouse.io/embed/job_app?x=1") == set()
    assert harvester.extract_slugs("https://unstop.com/internships/foo-123") == set()


def test_harvester_adds_new_slug_from_postings(conn):
    jobs = [_job(1, "https://unstop.com/jobs/x", "https://boards.greenhouse.io/newco/jobs/9"),
            _job(2, "https://www.linkedin.com/jobs/view/1", "https://jobs.lever.co/leverco/1",
                 source="linkedin"),
            _job(3, "https://unstop.com/jobs/y")]
    new = harvester.harvest(conn, jobs)
    assert set(new) == {("greenhouse", "newco"), ("lever", "leverco")}
    rows = {r["slug"]: r for r in dbm.all_slugs(conn)}
    assert rows["newco"]["discovered_from"] == "unstop:1"
    assert rows["newco"]["poll_tier"] == "warm"
    assert harvester.harvest(conn, jobs) == []  # idempotent


def test_seed_load_idempotent(conn):
    seeds = {"greenhouse": ["a", "b"], "lever": ["c"]}
    assert slug_index.load_seeds(conn, seeds) == 3
    assert slug_index.load_seeds(conn, seeds) == 0
    assert all(r["poll_tier"] == "cold" for r in dbm.all_slugs(conn))


SC = {"warm_interval_hours": 24, "cold_interval_hours": 168, "hot_window_days": 30,
      "retire_after_404s": 5, "max_slugs_per_run": 400}


def test_due_selection_by_tier(conn):
    now = utcnow()
    for slug, tier, ago in [("h", "hot", 1), ("w_recent", "warm", 2), ("w_old", "warm", 30),
                            ("c_recent", "cold", 48), ("c_old", "cold", 200), ("new", "cold", None)]:
        dbm.upsert_slug(conn, "greenhouse", slug, "t", tier)
        if ago is not None:
            dbm.update_slug(conn, "greenhouse", slug,
                            last_polled_at=(now - timedelta(hours=ago)).isoformat())
    due = [r["slug"] for r in slug_index.due_slugs(conn, SC, now)]
    assert set(due) == {"h", "w_old", "c_old", "new"}
    assert due[0] == "h"


def test_promote_demote_retire(conn):
    dbm.upsert_slug(conn, "lever", "x", "t", "warm")
    row = lambda: next(r for r in dbm.all_slugs(conn, True) if r["slug"] == "x")
    slug_index.record_success(conn, row(), 5, matched=True, sc=SC)
    assert row()["poll_tier"] == "hot"
    later = utcnow() + timedelta(days=31)
    slug_index.record_success(conn, row(), 5, matched=False, sc=SC, now=later)
    assert row()["poll_tier"] == "warm"
    for _ in range(3):
        slug_index.record_failure(conn, row(), is_404=True, sc=SC)
    assert row()["poll_tier"] == "cold" and not row()["retired"]
    for _ in range(2):
        slug_index.record_failure(conn, row(), is_404=True, sc=SC)
    assert row()["retired"] == 1
    assert all(r["slug"] != "x" for r in dbm.all_slugs(conn))


def test_ats_readers_parse_fixtures(cfg, httpx_mock):
    from internfinder.http import get_client
    httpx_mock.add_response(url=ats.GREENHOUSE_URL.format(slug="g"),
                            text=fixture_text("greenhouse_jobs.json"))
    httpx_mock.add_response(url=ats.LEVER_URL.format(slug="l"),
                            text=fixture_text("lever_postings.json"))
    httpx_mock.add_response(url=ats.ASHBY_URL.format(slug="a"),
                            text=fixture_text("ashby_board.json"))
    c = get_client(cfg.http)
    for name, slug in [("greenhouse", "g"), ("lever", "l"), ("ashby", "a")]:
        jobs = ats.READERS[name](c, slug)
        assert len(jobs) == 4, name
        assert all(j.direct_ats_link and j.source == f"ats:{name}" for j in jobs)
        assert all(j.id == f"ats:{name}:{slug}:{j.source_id.split(':', 1)[1]}" for j in jobs)
        assert all(j.url.startswith("https://") for j in jobs)


def test_ats_collector_polls_due_and_tiers(cfg, conn, httpx_mock):
    board = {"jobs": [
        {"id": 1, "title": "Product Management Intern", "absolute_url": "https://x/1",
         "location": {"name": "Bengaluru, India"}, "content": "&lt;p&gt;summer internship&lt;/p&gt;",
         "updated_at": "2026-12-01T00:00:00Z"},
        {"id": 2, "title": "Senior Backend Engineer", "absolute_url": "https://x/2",
         "location": {"name": "Remote"}, "content": "", "updated_at": "2026-12-01T00:00:00Z"}]}
    cfg.seed_slugs = {"greenhouse": ["good", "gone"]}
    httpx_mock.add_response(url=ats.GREENHOUSE_URL.format(slug="good"), text=json.dumps(board))
    httpx_mock.add_response(url=ats.GREENHOUSE_URL.format(slug="gone"), status_code=404)
    jobs = ATSCollector().collect(cfg, conn)
    assert [j.title for j in jobs] == ["Product Management Intern"]  # prefilter keeps interns
    rows = {r["slug"]: r for r in dbm.all_slugs(conn)}
    assert rows["good"]["poll_tier"] == "hot" and rows["good"]["job_count_last_run"] == 2
    assert rows["gone"]["consecutive_404s"] == 1
    # second run: 'good' is hot -> due again; 'gone' is cold+recent -> not due
    due = {r["slug"] for r in slug_index.due_slugs(conn, cfg.source("ats"))}
    assert due == {"good"}
