import re
from datetime import UTC, datetime, timedelta

import httpx

from internfinder import db as dbm
from internfinder import pipeline
from internfinder.collectors.unstop import BROWSE_URL
from internfinder.delivery import digest, email_sender, telegram_sender
from internfinder.models import JobPosting, WatcherEvent

from .conftest import fixture_text

NOW = datetime(2026, 12, 12, 12, 0, tzinfo=UTC)


def _j(i, score, **kw):
    return JobPosting(id=f"x:{i}", source="x", source_id=str(i), title=f"T{i}", company="C",
                      url=f"https://u/{i}", score=score, score_reasons=[f"+{score} r"], **kw)


def test_digest_sections_and_cap(cfg):
    ranked = [_j(1, 90), _j(2, 50), _j(3, 49)] + [_j(10 + i, 30) for i in range(15)] + [_j(99, 5)]
    ev = [WatcherEvent("https://f", "Firm", "h", NOW, "1 line(s) added\n+ Deadline 15 Jan")]
    d = digest.build(ranked, ev, cfg.weights, 10, NOW)
    assert [j.id for j in d.top] == ["x:1", "x:2"]
    assert len(d.borderline) == 10 and d.borderline[0].id == "x:3"
    assert all(j.id != "x:99" for j in d.top + d.borderline)
    text = digest.to_text(d)
    assert "== TOP (2) ==" in text and "Deadline 15 Jan" in text and "why: +90 r" in text


def test_best_url_prefers_ats_apply():
    j = _j(1, 60, direct_ats_link=True, apply_url="https://boards.greenhouse.io/a/jobs/1")
    assert digest.best_url(j) == "https://boards.greenhouse.io/a/jobs/1"
    assert digest.best_url(_j(2, 60, apply_url="https://acct/login")) == "https://u/2"


def test_age_strings():
    assert digest.age(_j(1, 1, posted_at=NOW - timedelta(hours=5)), NOW) == "5h ago"
    assert digest.age(_j(1, 1, posted_at=NOW - timedelta(days=3)), NOW) == "3d ago"


def test_telegram_chunks():
    text = "\n".join("line %d " % i + "x" * 100 for i in range(200))
    parts = telegram_sender.chunks(text, 1000)
    assert all(len(p) <= 1000 for p in parts) and "".join(parts).count("line") == 200


def test_telegram_send(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "t")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "c")
    sent = []
    client = httpx.Client(transport=httpx.MockTransport(
        lambda r: sent.append(r) or httpx.Response(200, json={"ok": True})))
    d = digest.Digest([_j(1, 80)], [], [], NOW)
    assert telegram_sender.send(d, client) and len(sent) == 1


def test_senders_skip_when_unconfigured(monkeypatch):
    for k in email_sender.ENV + telegram_sender.ENV:
        monkeypatch.delenv(k, raising=False)
    d = digest.Digest([_j(1, 80)], [], [], NOW)
    assert email_sender.send(d, "h", 1) is False and telegram_sender.send(d) is False


def test_email_send(monkeypatch):
    monkeypatch.setenv("SMTP_USER", "me@example.com")
    monkeypatch.setenv("SMTP_PASSWORD", "pw")
    monkeypatch.setenv("DIGEST_EMAIL_TO", "me@example.com")
    calls = {}

    class FakeSMTP:
        def __init__(self, host, port, timeout):
            calls["host"] = host

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def login(self, u, p):
            calls["login"] = u

        def sendmail(self, frm, to, msg):
            calls["msg"] = msg

    d = digest.Digest([_j(1, 80)], [], [], NOW)
    assert email_sender.send(d, "smtp.example", 465, smtp_factory=FakeSMTP)
    import email
    from email.header import decode_header, make_header
    subj = str(make_header(decode_header(email.message_from_string(calls["msg"])["Subject"])))
    assert calls["login"] == "me@example.com" and subj.startswith("Internships: 1 top")


# ---------- end to end (offline) ----------

UNSTOP = re.compile(re.escape(BROWSE_URL) + r".*")


def _e2e_cfg(cfg):
    cfg.sources["unstop"].update(enabled=True, opportunity_types=["internships"], keywords=[],
                                 max_pages=1)
    cfg.filters.max_posting_age_days = 3650  # fixture ages are frozen in time
    return cfg


def test_second_run_digest_is_empty(cfg, httpx_mock):
    _e2e_cfg(cfg)
    httpx_mock.add_response(url=UNSTOP, text=fixture_text("unstop_search.json"),
                            is_reusable=True)
    r1 = pipeline.run(cfg, send=False)
    r2 = pipeline.run(cfg, send=False)
    assert r1["counts"]["survivors"] > 0
    assert r2["counts"]["survivors"] == 0 and r2["digest"].top == [] \
        and r2["digest"].borderline == []
    conn = dbm.connect(cfg.data_dir / "state.db")
    assert conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 2
    assert (cfg.data_dir / "last_digest.txt").exists()


def test_dry_run_writes_no_jobs(cfg, httpx_mock, capsys):
    _e2e_cfg(cfg)
    httpx_mock.add_response(url=UNSTOP, text=fixture_text("unstop_search.json"))
    pipeline.run(cfg, dry_run=True)
    out = capsys.readouterr().out
    assert "== TOP" in out
    conn = dbm.connect(cfg.data_dir / "state.db")
    assert conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 0
    assert conn.execute("SELECT dry_run FROM runs").fetchone()[0] == 1


def test_dead_source_does_not_stop_run(cfg, httpx_mock):
    _e2e_cfg(cfg)
    cfg.sources["internshala"].update(enabled=True, categories=["x"], max_pages=1)
    httpx_mock.add_response(url=UNSTOP, text=fixture_text("unstop_search.json"))
    httpx_mock.add_response(url=re.compile(r"https://internshala\.com/.*"), status_code=500)
    r = pipeline.run(cfg, send=False)
    assert "internshala" in r["errors"] and r["counts"]["unstop"] > 0


def test_only_flag(cfg, httpx_mock):
    _e2e_cfg(cfg)
    cfg.sources["unstop"]["enabled"] = False
    httpx_mock.add_response(url=UNSTOP, text=fixture_text("unstop_search.json"))
    r = pipeline.run(cfg, only="unstop", send=False)
    assert r["counts"]["unstop"] > 0


def test_email_rejects_address_without_tld(monkeypatch):
    """Seen live: DIGEST_EMAIL_TO='x@gmail' (missing .com) produced a bounce, not an error."""
    import pytest

    from internfinder.delivery import email_sender
    assert email_sender.valid_address("a.b@gmail.com")
    assert not email_sender.valid_address("devansh@gmail")
    assert not email_sender.valid_address("devansh gmail.com")
    monkeypatch.setenv("SMTP_USER", "me@gmail.com")
    monkeypatch.setenv("SMTP_PASSWORD", "abcd efgh")
    monkeypatch.setenv("DIGEST_EMAIL_TO", "devansh@gmail")
    with pytest.raises(ValueError, match="missing '.com'"):
        email_sender.send(None, "h", 465, smtp_factory=lambda *a, **k: 1 / 0)
