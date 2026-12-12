import shutil

import httpx
import pytest

from internfinder import db as dbm
from internfinder import pipeline
from internfinder.config import ConfigError, load_config
from internfinder.http import PoliteClient, RateLimiter
from internfinder.models import JobPosting

from .conftest import ROOT


def test_config_loads(cfg):
    assert "product_mgmt" in cfg.roles
    assert cfg.weights.digest_top_threshold == 50
    assert cfg.filters.max_posting_age_days == 14


def test_config_missing_key_fails_loudly(tmp_path):
    cdir = tmp_path / "config"
    shutil.copytree(ROOT / "config", cdir)
    p = cdir / "weights.yaml"
    p.write_text(p.read_text().replace("unpaid: -30\n", ""))
    with pytest.raises(ConfigError, match="unpaid"):
        load_config(cdir, tmp_path)


def test_config_malformed_yaml(tmp_path):
    cdir = tmp_path / "config"
    shutil.copytree(ROOT / "config", cdir)
    (cdir / "roles.yaml").write_text("product: [unclosed")
    with pytest.raises(ConfigError, match="Malformed"):
        load_config(cdir, tmp_path)


def test_init_db_idempotent(conn):
    dbm.init_db(conn)
    dbm.init_db(conn)
    assert {"jobs", "known_slugs", "watcher_state", "applied", "runs"} <= dbm.table_names(conn)


def test_insert_jobs_no_duplicates(conn):
    j = JobPosting(id="x:1", source="x", source_id="1", title="T", company="C", url="u")
    assert dbm.insert_jobs(conn, [j]) == 1
    assert dbm.insert_jobs(conn, [j]) == 0
    assert dbm.all_jobs(conn)[0].id == "x:1"


def test_http_retries_on_429(cfg):
    calls = {"n": 0}

    def handler(req):
        calls["n"] += 1
        return httpx.Response(429 if calls["n"] < 2 else 200, text="ok")

    cfg.http.max_retries = 3
    c = PoliteClient(cfg.http, transport=httpx.MockTransport(handler))
    import tenacity
    c._request.retry.wait = tenacity.wait_none()
    r = c.get("https://example.com/a")
    assert r.status_code == 200 and calls["n"] == 2


def test_rate_limiter_spacing():
    import time
    rl = RateLimiter(0.2, {})
    t = time.monotonic()
    rl.wait("h")
    rl.wait("h")
    assert time.monotonic() - t >= 0.19


def test_dry_run_zero_collectors(cfg):
    res = pipeline.run(cfg, dry_run=True)
    conn = dbm.connect(cfg.data_dir / "state.db")
    rows = conn.execute("SELECT * FROM runs").fetchall()
    assert len(rows) == 1 and rows[0]["finished_at"]
    assert res["errors"] == {}


def test_failing_collector_isolated(cfg, monkeypatch):
    monkeypatch.setitem(pipeline.COLLECTORS, "boom", "tests.boom_collector:Boom")
    cfg.sources["boom"] = {"enabled": True}
    res = pipeline.run(cfg, dry_run=True)
    assert "boom" in res["errors"]
