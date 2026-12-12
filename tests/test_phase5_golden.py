"""Golden-file test: 40 postings in -> exact survivors, order, reasons, rejections."""
from datetime import UTC, datetime, timedelta

import yaml

from internfinder.models import JobPosting
from internfinder.processing import process

from .conftest import FIXTURES

NOW = datetime(2026, 12, 12, 12, 0, tzinfo=UTC)


def _posting(d: dict) -> JobPosting:
    d = dict(d)
    hours = d.pop("hours_ago", None)
    source, sid = d["id"].split(":", 1) if not d["id"].startswith("ats:") else \
        (d["source"], d["id"][len(d["source"]) + 1:])
    d.setdefault("url", f"https://example.test/{d['id']}")
    return JobPosting(source_id=sid, posted_at=NOW - timedelta(hours=hours) if hours else None,
                      first_seen_at=NOW, **d)


def _load():
    fx = yaml.safe_load((FIXTURES / "golden_postings.yaml").read_text(encoding="utf-8"))
    exp = yaml.safe_load((FIXTURES / "golden_expected.yaml").read_text(encoding="utf-8"))
    return fx, exp


def test_fixture_has_40_postings():
    fx, _ = _load()
    assert len(fx["postings"]) == 40


def test_golden(cfg):
    fx, exp = _load()
    cfg.weights.targets = []
    res = process([_posting(p) for p in fx["postings"]], cfg, NOW,
                  existing_ids={h["id"] for h in fx["history"]},
                  history=[_posting(h) for h in fx["history"]],
                  hot_companies=set(fx["hot_companies"]))

    got = [(j.id, j.score, j.score_reasons) for j in res.ranked]
    want = [(s["id"], s["score"], s["reasons"]) for s in exp["survivors"]]
    assert got == want

    by_id = {j.id: j for j in res.ranked}
    for s in exp["survivors"]:
        if "merged" in s:
            assert by_id[s["id"]].merged_ids == sorted(s["merged"])
        if "apply_url" in s:
            assert by_id[s["id"]].apply_url == s["apply_url"]

    assert {j.id: j.reject_reason for j in res.rejected} == exp["rejected"]
    assert res.already_seen == exp["already_seen"]
    assert res.merged_away == exp["merged_away"]
