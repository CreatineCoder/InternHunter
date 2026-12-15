import base64
import re

from internfinder import db as dbm
from internfinder.collectors import watchers
from internfinder.collectors.gmail_alerts import GmailAlertsCollector, parse_alert_html
from internfinder.collectors.internshala import InternshalaCollector, parse_age, parse_listing
from internfinder.collectors.linkedin_guest import (
    SEARCH_URL,
    LinkedInGuestCollector,
    build_queries,
    parse_cards,
)
from internfinder.config import WatcherSpec

from .conftest import fixture_text

# ---------- LinkedIn guest ----------

def test_linkedin_parse_cards():
    jobs = parse_cards(fixture_text("linkedin_guest.html"))
    assert len(jobs) == 10
    j = jobs[0]
    assert j.id.startswith("linkedin:") and j.title and j.company and j.location
    assert "?" not in j.url


def test_linkedin_queries_one_per_family_plus_under10(cfg):
    qs = build_queries(cfg)
    fams = {q["_family"] for q in qs}
    assert fams == set(cfg.roles)
    assert sum(1 for q in qs if q.get("f_EA") == "true") == len(cfg.roles)
    assert all("sortBy" not in q and "f_E" not in q and "f_JT" not in q for q in qs)
    assert not any("f_C" in q for q in qs)  # works with zero company ids
    cfg.sources["linkedin_guest"]["company_ids"] = [1234, 5678]
    assert any(q.get("f_C") == "1234,5678" for q in build_queries(cfg))


def test_linkedin_collector_marks_under10(cfg, httpx_mock):
    cfg.roles = {"growth": ["growth"]}
    cfg.sources["linkedin_guest"]["max_pages"] = 1
    html = fixture_text("linkedin_guest.html")
    httpx_mock.add_response(url=re.compile(re.escape(SEARCH_URL) + r"(?!.*f_EA).*"), text=html)
    httpx_mock.add_response(url=re.compile(re.escape(SEARCH_URL) + r".*f_EA=true.*"),
                            text=html)
    jobs = LinkedInGuestCollector().collect(cfg, None)
    assert len(jobs) == 10 and all(j.applicant_count == 9 for j in jobs)


def test_linkedin_429_raises_not_retries_harder(cfg, httpx_mock):
    cfg.roles = {"growth": ["growth"]}
    httpx_mock.add_response(url=re.compile(re.escape(SEARCH_URL) + ".*"), status_code=429)
    try:
        LinkedInGuestCollector().collect(cfg, None)
    except RuntimeError as e:
        assert "429" in str(e)
    else:
        raise AssertionError("expected RuntimeError")


# ---------- Internshala ----------

def test_internshala_parse_listing():
    jobs = parse_listing(fixture_text("internshala_list.html"))
    assert len(jobs) >= 10
    assert all(j.id.startswith("internshala:") and "intern" in j.title.lower() for j in jobs)
    assert any(j.stipend_text for j in jobs)
    assert all(j.url.startswith("https://internshala.com/internship/detail/") for j in jobs)


def test_internshala_age():
    assert parse_age("3 weeks ago") is not None
    assert parse_age("Today") is not None
    assert parse_age("Be an early applicant") is None


def test_internshala_collector_stops_when_no_new(cfg, httpx_mock):
    cfg.sources["internshala"].update(categories=["product-management"], max_pages=3)
    html = fixture_text("internshala_list.html")
    httpx_mock.add_response(url="https://internshala.com/internships/product-management-internship/",
                            text=html)
    httpx_mock.add_response(
        url="https://internshala.com/internships/product-management-internship/page-2/", text=html)
    jobs = InternshalaCollector().collect(cfg, None)  # page 2 repeats -> stop, no page 3
    assert len(jobs) == len(parse_listing(html))


# ---------- Gmail ----------

def test_gmail_parse_linkedin_and_naukri():
    jobs = {j.id: j for j in parse_alert_html(fixture_text("gmail_linkedin_alert.html"), "m1")}
    assert set(jobs) == {"linkedin:4411111111", "linkedin:4422222222", "naukri:101224500123"}
    a = jobs["linkedin:4411111111"]
    assert (a.title, a.company) == ("Product Management Intern", "Acme Fintech")
    assert a.location.startswith("Bengaluru") and a.url == "https://www.linkedin.com/jobs/view/4411111111/"
    b = jobs["linkedin:4422222222"]
    assert (b.title, b.company, b.is_remote) == ("Growth Marketing Intern", "Zeta Labs", True)
    n = jobs["naukri:101224500123"]
    assert (n.company, n.location) == ("Foo Pvt Ltd", "Mumbai")


def test_gmail_skips_without_credentials(cfg, monkeypatch):
    for k in ("GMAIL_CLIENT_ID", "GMAIL_CLIENT_SECRET", "GMAIL_REFRESH_TOKEN"):
        monkeypatch.delenv(k, raising=False)
    assert GmailAlertsCollector().collect(cfg, None) == []


class _Exec:
    def __init__(self, v):
        self.v = v

    def execute(self):
        return self.v


class FakeGmail:
    def __init__(self, html):
        data = base64.urlsafe_b64encode(html.encode()).decode()
        self.msg = {"payload": {"mimeType": "multipart/alternative", "parts": [
            {"mimeType": "text/html", "body": {"data": data}}]}}
        self.fetched = []

    def users(self):
        return self

    def messages(self):
        return self

    def list(self, **kw):
        return _Exec({"messages": [{"id": "m1"}, {"id": "m2"}]})

    def get(self, userId, id, format):
        self.fetched.append(id)
        return _Exec(self.msg)


def test_gmail_skips_processed_messages(cfg, conn):
    svc = FakeGmail(fixture_text("gmail_linkedin_alert.html"))
    dbm.mark_gmail(conn, ["m1"])
    c = GmailAlertsCollector(service=svc)
    jobs = c.collect(cfg, conn)
    assert svc.fetched == ["m2"] and c.processed_ids == ["m2"] and len(jobs) == 3


# ---------- Watchers ----------

PAGE = """<html><head><script>var csrf='abc'</script></head><body>
<h1>Students</h1><p>Applications for Summer 2028 internships open in spring.</p>
<p>Page generated 2026-12-12T08:00:00Z at 10:31 am</p>
<input name="csrf_token" value="Zx9fq83hKd02nd8sLqP0aa1bb2cc3dd4ee5ff">
</body></html>"""


def _watch_cfg(cfg):
    cfg.watchers = [WatcherSpec(label="Firm", url="https://firm.example/students")]
    return cfg


def test_watcher_unchanged_no_event_and_volatile_ignored(cfg, conn, httpx_mock):
    _watch_cfg(cfg)
    httpx_mock.add_response(url="https://firm.example/students", text=PAGE)
    volatile = PAGE.replace("08:00:00Z", "09:15:42Z").replace("10:31", "11:02").replace(
        "Zx9fq83hKd02nd8sLqP0aa1bb2cc3dd4ee5ff", "Qq1fq83hKd02nd8sLqP0aa1bb2cc3dd4ee5zz")
    httpx_mock.add_response(url="https://firm.example/students", text=volatile)
    e1, _ = watchers.check(cfg, conn)
    e2, _ = watchers.check(cfg, conn)
    assert e1 == [] and e2 == []


def test_watcher_mutated_emits_exactly_one(cfg, conn, httpx_mock):
    _watch_cfg(cfg)
    httpx_mock.add_response(url="https://firm.example/students", text=PAGE)
    mutated = PAGE.replace("open in spring.", "are now OPEN. Deadline: 15 January 2027.")
    httpx_mock.add_response(url="https://firm.example/students", text=mutated, is_reusable=True)
    watchers.check(cfg, conn)
    e2, _ = watchers.check(cfg, conn)
    e3, _ = watchers.check(cfg, conn)
    assert len(e2) == 1 and e3 == []
    assert "Deadline: 15 January 2027" in e2[0].diff_summary
    assert e2[0].label == "Firm"


def test_watcher_failure_isolated(cfg, conn, httpx_mock):
    cfg.watchers = [WatcherSpec("Dead", "https://dead.example/"),
                    WatcherSpec("Alive", "https://alive.example/")]
    httpx_mock.add_response(url="https://dead.example/", status_code=403)
    httpx_mock.add_response(url="https://alive.example/", text=PAGE)
    events, errors = watchers.check(cfg, conn)
    assert list(errors) == ["Dead"] and dbm.get_watcher(conn, "https://alive.example/")


def test_watcher_ignores_non_hiring_churn(cfg, conn, httpx_mock):
    """Corporate careers pages rotate stories constantly; only hiring changes alert."""
    _watch_cfg(cfg)
    httpx_mock.add_response(url="https://firm.example/students", text=PAGE)
    churn = PAGE.replace("<h1>Students</h1>", "<h1>Students</h1><p>Read our new CEO letter</p>")
    httpx_mock.add_response(url="https://firm.example/students", text=churn)
    watchers.check(cfg, conn)
    e2, _ = watchers.check(cfg, conn)
    assert e2 == []
    # ...but the baseline moved, so a later hiring change diffs against the new page
    assert "CEO letter" in dbm.get_watcher(conn, "https://firm.example/students")["content_text"]


def test_watchers_many_pages_parallel_and_isolated(cfg, conn, httpx_mock):
    cfg.watchers = [WatcherSpec(f"F{i}", f"https://f{i}.example/careers") for i in range(40)]
    for i in range(40):
        if i % 10 == 0:
            httpx_mock.add_response(url=f"https://f{i}.example/careers", status_code=403)
        else:
            httpx_mock.add_response(url=f"https://f{i}.example/careers", text=PAGE)
    events, errors = watchers.check(cfg, conn)
    assert events == [] and sorted(errors) == ["F0", "F10", "F20", "F30"]
    assert dbm.get_watcher(conn, "https://f1.example/careers")


def test_firm_list_and_generated_watchers_are_sane():
    import yaml

    from internfinder.config import load_config
    root = __import__("pathlib").Path(__file__).resolve().parent.parent
    firms = yaml.safe_load((root / "config" / "consulting_firms.yaml").read_text(
        encoding="utf-8"))["firms"]
    assert len(firms) >= 200
    assert len({f["name"] for f in firms}) == len(firms)
    assert all(f.get("domain") and f.get("group") for f in firms)
    cfg = load_config()
    urls = [w.url for w in cfg.watchers]
    assert len(urls) >= 100 and len(urls) == len(set(urls))
    assert all(u.startswith("https://") for u in urls)
