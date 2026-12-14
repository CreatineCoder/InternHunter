import shutil
from pathlib import Path

import pytest

from internfinder import db as dbm
from internfinder import http as httpm
from internfinder.config import load_config

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = Path(__file__).resolve().parent / "fixtures"


@pytest.fixture
def cfg(tmp_path):
    cdir = tmp_path / "config"
    shutil.copytree(ROOT / "config", cdir)
    c = load_config(cdir, tmp_path / "data")
    # no sleeping in tests
    c.http.default_min_interval_seconds = 0
    c.http.per_host_min_interval_seconds = {}
    c.http.max_retries = 1
    # hand-derived expected scores assume base weights; the bonus has its own test
    c.weights.role_family_bonus = {}
    # tests never touch the network unless a test enables a source and mocks it
    for s in c.sources.values():
        s["enabled"] = False
    return c


@pytest.fixture
def conn():
    c = dbm.connect(":memory:")
    dbm.init_db(c)
    yield c
    c.close()


@pytest.fixture(autouse=True)
def reset_client():
    httpm.set_client(None)
    yield
    httpm.set_client(None)


def fixture_text(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")
