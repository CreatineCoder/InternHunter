import json
import re

from internfinder import db as dbm
from internfinder import pipeline
from internfinder.collectors.unstop import BROWSE_URL, UnstopCollector, eligibility_text
from internfinder.collectors.yc import YCCollector, parse_relative

from .conftest import fixture_text

UNSTOP = re.compile(re.escape(BROWSE_URL) + r".*")
YC_ROLE = re.compile(r"https://www\.ycombinator\.com/jobs/.*")
YC_CO = re.compile(r"https://www\.ycombinator\.com/companies/.*")


def _unstop_cfg(cfg):
    sc = cfg.sources["unstop"]
    sc.update(opportunity_types=["internships"], keywords=[], max_pages=1)
    return cfg


def _yc_cfg(cfg):
    cfg.sources["yc"].update(roles=["product-manager"], locations=["india"],
                             max_company_lookups=2)
    return cfg


def test_unstop_parses_fixture(cfg, httpx_mock):
    httpx_mock.add_response(url=UNSTOP, text=fixture_text("unstop_search.json"))
    jobs = UnstopCollector().collect(_unstop_cfg(cfg), None)
    raw = json.loads(fixture_text("unstop_search.json"))["data"]["data"]
    assert len(jobs) == len(raw) > 0
    j = jobs[0]
    assert j.id == f"unstop:{raw[0]['id']}" and j.source == "unstop"
    assert j.url.startswith("https://unstop.com/")
    assert j.title and j.company
    assert any(x.eligibility_text for x in jobs)


def test_unstop_eligibility_is_parsed_not_inferred():
    item = {"filters": [{"type": "eligible", "name": "Undergraduate"}],
            "regnRequirements": {"eligibility": json.dumps(
                {"sector": ["students"], "studentPassoutYearsSelected": [2027, 2028]})}}
    t = eligibility_text(item)
    assert "Undergraduate" in t and "2028" in t


def test_yc_parses_fixture(cfg, httpx_mock):
    httpx_mock.add_response(url=YC_ROLE, text=fixture_text("yc_role.html"),
                            is_reusable=True)
    httpx_mock.add_response(url=YC_CO, text=fixture_text("yc_company.html"), is_reusable=True)
    jobs = YCCollector().collect(_yc_cfg(cfg), None)
    assert len(jobs) == 6
    assert all(j.id.startswith("yc:") and j.yc_batch for j in jobs)
    assert any(j.team_size for j in jobs)


def test_parse_relative():
    assert parse_relative("28 days") is not None
    assert parse_relative("almost 3 years") is not None
    assert parse_relative("garbage") is None


def test_rerun_no_duplicates(cfg, httpx_mock):
    _unstop_cfg(cfg)
    _yc_cfg(cfg)
    cfg.sources["unstop"]["enabled"] = cfg.sources["yc"]["enabled"] = True
    httpx_mock.add_response(url=UNSTOP, text=fixture_text("unstop_search.json"),
                            is_reusable=True)
    httpx_mock.add_response(url=YC_ROLE, text=fixture_text("yc_role.html"), is_reusable=True)
    httpx_mock.add_response(url=YC_CO, text=fixture_text("yc_company.html"), is_reusable=True)
    r1 = pipeline.run(cfg)
    r2 = pipeline.run(cfg)
    conn = dbm.connect(cfg.data_dir / "state.db")
    n = conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
    distinct = conn.execute("SELECT COUNT(DISTINCT id) FROM jobs").fetchone()[0]
    # only survivors are stored (rejected postings are re-filtered each run, never stored)
    assert n == distinct == r1["counts"]["survivors"] > 0
    assert conn.execute("SELECT COUNT(*) FROM jobs WHERE reject_reason IS NOT NULL"
                        ).fetchone()[0] == 0
    # second run: nothing new is delivered, nothing is stored twice
    assert r2["counts"]["survivors"] == 0 and r2["counts"]["inserted"] == 0
    assert r2["counts"]["rejected"] == r1["counts"]["rejected"]
