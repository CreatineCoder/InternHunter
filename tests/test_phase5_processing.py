"""Unit tests for normalize / dedupe / filters / scorer. Written before the implementation."""
from datetime import UTC, datetime, timedelta

import pytest

from internfinder.models import JobPosting
from internfinder.processing import dedupe, filters, normalize, scorer

NOW = datetime(2026, 12, 12, 12, 0, tzinfo=UTC)


def J(i="1", source="unstop", title="Product Management Intern", company="Acme",
      location="Bengaluru", **kw):
    return JobPosting(id=f"{source}:{i}", source=source, source_id=i, title=title,
                      company=company, location=location, url=f"https://{source}/{i}", **kw)


# ---------------- normalize ----------------

@pytest.mark.parametrize("raw,norm", [
    ("Acme Technologies Pvt. Ltd.", "acme"),
    ("  ZETA   Labs Private Limited ", "zeta labs"),
    ("Foo Inc.", "foo"),
    ("Razorpay Software Private Limited", "razorpay software"),
    ("HDFC securities", "hdfc securities"),
])
def test_company_norm(raw, norm):
    assert normalize.company_norm(raw) == norm


@pytest.mark.parametrize("text,days", [
    ("3 days ago", 3), ("Posted 1 week ago", 7), ("2 weeks ago", 14), ("yesterday", 1),
    ("an hour ago", 0), ("Today", 0), ("1 month ago", 30), ("30+ days ago", 30),
])
def test_relative_dates(text, days):
    dt = normalize.parse_relative_date(text, NOW)
    assert dt is not None and (NOW - dt).days == days


@pytest.mark.parametrize("text,years", [
    ("We need 3+ years of experience in product", 3),
    ("Experience: 0-1 years", 0),
    ("Minimum experience: 5 years.", 5),
    ("2 years experience preferred; founded 10 years ago", 2),
    ("Our company is 10 years old", None),
    ("Freshers welcome", None),
])
def test_years_experience(text, years):
    assert normalize.extract_years(text) == years


def test_normalize_sets_fields():
    j = normalize.normalize(J(company="Acme Pvt Ltd", description="1+ years of experience",
                              posted_at=datetime(2026, 12, 10)), NOW)
    assert j.company_norm == "acme" and j.years_experience == 1
    assert j.posted_at.tzinfo is not None


def test_role_family_assignment(cfg):
    assert normalize.role_family("Product Management Intern", cfg.roles) == "product_mgmt"
    assert normalize.role_family("Growth Marketing Intern", cfg.roles) == "growth"
    assert normalize.role_family("Founder's Office Intern", cfg.roles) == "strategy"
    assert normalize.role_family("Business Analyst Intern", cfg.roles) == "product_analyst"
    assert normalize.role_family("Graphic Design Intern", cfg.roles) is None


# ---------------- dedupe ----------------

def test_exact_dedupe_on_id():
    a, b = J(), J()
    b.stipend_text = "INR 20000"
    out = dedupe.merge([normalize.normalize(a, NOW), normalize.normalize(b, NOW)], 88)
    assert len(out) == 1 and out[0].stipend_text == "INR 20000"


def test_cross_source_merge_prefers_ats_and_unions_enrichment():
    li = J("9", "linkedin", "Product Management Intern", "Acme Technologies", "Bengaluru, Karnataka, India",
           applicant_count=5)
    un = J("7", "unstop", "Product Management Internship", "Acme Pvt Ltd", "Bangalore",
           eligibility_text="student batches: 2028", stipend_text="INR 25000 monthly")
    gh = J("acme:1", "ats:greenhouse", "Product Management Intern", "Acme", "Bengaluru, India",
           direct_ats_link=True, apply_url="https://boards.greenhouse.io/acme/jobs/1")
    out = dedupe.merge([normalize.normalize(x, NOW) for x in (li, un, gh)], 88)
    assert len(out) == 1
    m = out[0]
    assert m.source == "ats:greenhouse" and m.direct_ats_link
    assert m.apply_url == "https://boards.greenhouse.io/acme/jobs/1"
    assert m.eligibility_text == "student batches: 2028" and m.stipend_text == "INR 25000 monthly"
    assert m.applicant_count == 5
    assert set(m.merged_ids) == {"linkedin:9", "unstop:7", "ats:greenhouse:acme:1"}


def test_link_preference_order():
    assert dedupe.link_rank("ats:lever") < dedupe.link_rank("careers") < \
        dedupe.link_rank("unstop") < dedupe.link_rank("linkedin")
    assert dedupe.link_rank("yc") == dedupe.link_rank("unstop")


def test_no_merge_different_company_or_title():
    a = J("1", company="Acme", title="Product Management Intern")
    b = J("2", source="linkedin", company="Zeta", title="Product Management Intern")
    c = J("3", source="linkedin", company="Acme", title="Growth Marketing Intern")
    out = dedupe.merge([normalize.normalize(x, NOW) for x in (a, b, c)], 88)
    assert len(out) == 3


def test_drop_seen_against_history():
    old = normalize.normalize(J("5", "linkedin", company="Acme Pvt Ltd"), NOW)
    new_same = normalize.normalize(J("8", "internshala", company="Acme", title="Product Management Internship"), NOW)
    brand_new = normalize.normalize(J("9", "internshala", company="Other"), NOW)
    kept = dedupe.drop_seen([new_same, brand_new], existing_ids={"linkedin:5"},
                            history=[old], threshold=88)
    assert [k.id for k in kept] == ["internshala:9"]


# ---------------- filters ----------------

@pytest.fixture
def F(cfg):
    return cfg.filters


def gate(job, F, now=NOW):
    return filters.job_gate(normalize.normalize(job, now), F, now)


def test_gate_passes_good_intern(F):
    assert gate(J(posted_at=NOW - timedelta(days=2)), F) is None


@pytest.mark.parametrize("kw,expect", [
    (dict(posted_at=NOW - timedelta(days=20)), "too old"),
    (dict(title="Senior Product Manager Intern"), "seniority"),
    (dict(title="Product Lead"), "seniority"),
    (dict(title="Software Engineer Intern"), "title blocklist"),
    (dict(title="SDE Intern"), "title blocklist"),
    (dict(title="Field Sales Intern"), "title blocklist"),
    (dict(description="Requires 3+ years of experience"), "experience"),
    (dict(location="San Francisco, CA"), "location"),
    (dict(location="Remote (US)", is_remote=True), "location"),
    (dict(title="Product Analyst", description="full time role"), "no intern signal"),
])
def test_job_gate_rejections(F, kw, expect):
    reason = gate(J(**kw), F)
    assert reason is not None and expect in reason


def test_manager_exempt_when_intern(F):
    assert gate(J(title="Product Manager Intern"), F) is None
    assert gate(J(title="Associate Product Manager - Intern"), F) is None


def test_remote_india_and_unknown_location_pass(F):
    assert gate(J(location="Remote", is_remote=True), F) is None
    assert gate(J(location="Work From Home"), F) is None
    assert gate(J(location=None), F) is None
    assert gate(J(location="Gurugram, Haryana, India"), F) is None


def test_intern_signal_from_description(F):
    assert gate(J(title="Business Analyst", description="6-month internship"), F) is None


def test_company_gate(F):
    assert "company blocklist" in filters.company_gate(
        J(company="TalentEdge Staffing Solutions"), F)
    assert "company blocklist" in filters.company_gate(J(company="ABC Manpower Services"), F)
    assert filters.company_gate(J(company="Acme"), F) is None
    old = J(source="yc", yc_batch="W12")
    assert "yc batch" in filters.company_gate(old, F)
    assert filters.company_gate(J(source="yc", yc_batch="S24", team_size=20), F) is None
    assert "team size" in filters.company_gate(J(source="yc", yc_batch="S24", team_size=2000), F)


def test_yc_batch_year():
    assert filters.yc_batch_year("S21") == 2021
    assert filters.yc_batch_year("Fall 2026") == 2026
    assert filters.yc_batch_year("X25") == 2025
    assert filters.yc_batch_year(None) is None


# ---------------- scorer ----------------

def S(job, cfg, hot=frozenset(), now=NOW):
    j = normalize.normalize(job, now)
    j.role_family = normalize.role_family(j.title, cfg.roles)
    return scorer.score(j, cfg.weights, ctx=scorer.Context(
        filters=cfg.filters, roles=cfg.roles, hot_companies=set(hot), now=now))


def test_score_reasons_explain_every_point(cfg):
    total, reasons = S(J(posted_at=NOW - timedelta(hours=10), applicant_count=3,
                         eligibility_text="student batches: 2027, 2028"), cfg)
    assert total == 25 + 20 + 15 + 15 + 10
    assert reasons == [
        "+25 role family: product_mgmt",
        "+20 intern/trainee in title",
        "+15 batch 2028 mentioned",
        "+15 under 10 applicants (3)",
        "+10 posted within 48h",
    ]


def test_score_negative_signals(cfg):
    total, reasons = S(J(stipend_text="unpaid", description="Multiple openings, bulk hiring"),
                       cfg)
    assert "-30 unpaid" in reasons and "-20 mass hiring signal" in reasons
    assert total == 25 + 20 - 30 - 20


def test_score_yc_ats_targets_sector_team(cfg):
    j = J(source="ats:greenhouse", company="Acme", direct_ats_link=True, yc_batch="S24",
          team_size=40, description="We are a fintech startup")
    total, reasons = S(j, cfg, hot={"acme"})
    assert "+10 direct ATS link" in reasons and "+10 YC company (S24)" in reasons
    assert "+40 target company" in reasons and "+8 sector match: fintech" in reasons
    assert "+5 team size in band (40)" in reasons
    assert total == 25 + 20 + 10 + 10 + 40 + 8 + 5


def test_targets_optional(cfg):
    cfg.weights.targets = []
    total, _ = S(J(), cfg, hot=set())
    assert total == 45  # still ranks with no targets


def test_explicit_targets_list(cfg):
    cfg.weights.targets = ["acme"]
    _, reasons = S(J(company="Acme Pvt Ltd"), cfg)
    assert "+40 target company" in reasons


def test_scorer_has_no_network_or_llm_imports():
    import inspect
    src = inspect.getsource(scorer)
    for bad in ("openai", "anthropic", "httpx", "requests", "http"):
        assert f"import {bad}" not in src and f"from {bad}" not in src


def test_role_family_priority_bonus(cfg):
    """Product roles must outrank equally-strong growth/analyst roles (live feedback)."""
    from datetime import timedelta

    from internfinder.config import load_config
    from internfinder.models import JobPosting, utcnow
    from internfinder.processing import process
    real = load_config(cfg.config_dir)  # the shipped weights, including the bonus
    assert real.weights.role_family_bonus.get("product_mgmt", 0) > 0
    now = utcnow()

    def mk(i, title):
        return JobPosting(id=f"t:{i}", source="t", source_id=str(i), title=title,
                          company=f"Co{i}", url=f"u{i}", location="Bengaluru",
                          posted_at=now - timedelta(days=5))
    res = process([mk(1, "Product Management Intern"), mk(2, "Growth Intern"),
                   mk(3, "Project Manager Intern"), mk(4, "Product Owner Intern")],
                  real, now)
    by = {j.title: j for j in res.ranked}
    assert by["Product Management Intern"].role_family == "product_mgmt"
    assert by["Product Owner Intern"].role_family == "product_mgmt"
    assert by["Project Manager Intern"].role_family == "project_mgmt"
    assert by["Product Management Intern"].score >= real.weights.digest_top_threshold
    assert by["Product Management Intern"].score > by["Growth Intern"].score
    assert any("priority: product_mgmt" in r for r in by["Product Management Intern"].score_reasons)


def test_unknown_family_in_bonus_fails_loudly(tmp_path):
    import shutil

    import pytest

    from internfinder.config import ConfigError, load_config
    root = __import__("pathlib").Path(__file__).resolve().parent.parent
    cdir = tmp_path / "config"
    shutil.copytree(root / "config", cdir)
    w = cdir / "weights.yaml"
    w.write_text(w.read_text().replace("product_mgmt: 20", "prodct_mgmt: 20"))
    with pytest.raises(ConfigError, match="unknown families"):
        load_config(cdir, tmp_path)
