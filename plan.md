# plan.md — Internship Discovery Engine

## 0. Context for the implementing agent

You are building a **single-user, fully automatic internship discovery engine**. One person
uses it. It runs unattended on GitHub Actions free tier. It never costs money.

Read this whole file before writing code. Implement **one phase at a time**, in order.
At the end of each phase, run that phase's acceptance checks and report results before
starting the next phase. Do not skip ahead. Do not implement later phases' files early.

### Who this is for
- Final target user: an IIT Kharagpur dual-degree student, **graduating 2028**.
- Wants: internships in India (or remote) in **product management, product analytics /
  business analytics, growth marketing, and strategy / founder's office** families.
- Also wants visibility on **tier-1/tier-2 consulting** application windows.
- Does NOT want: software engineering roles, senior roles, full-time roles, sales roles.

### Hard product rules — do not violate
1. **Never auto-submit an application.** This tool discovers and ranks. The human applies.
   Do not add form-filling, Selenium apply flows, or anything that POSTs to an employer.
2. **Never log into LinkedIn.** Use only the public logged-out guest endpoint and the
   user's own job-alert emails. No cookies, no `li_at` token, no authenticated session.
   Rationale: LinkedIn's ToS prohibit automated collection; the account is the user's real
   professional account and must not be put at risk.
3. **No paid services.** No residential proxies, no Apify, no paid APIs, no LLM API calls.
   If a source cannot be read for free, it is out of scope.
4. **No LLM in the scoring path.** Scoring is deterministic, rule-based, and tunable via
   YAML. This is for determinism and debuggability, not cost.
5. **Skip Naukri entirely.** It sits behind an Akamai-class bot manager and requires
   India-based residential proxies. Out of scope. The user will use Naukri's own email
   alerts manually, which Phase 4's Gmail collector picks up anyway.

### Build approach decision
Build **greenfield in Python**, with `python-jobspy` as a dependency for LinkedIn/Indeed.

Note: earlier in design discussion, forking `tomar-ayush/jobs-scrapper` was considered,
since it already has ATS collectors + GitHub Actions + digest. Decision reversed: a fork
carries dead code (Naukri, Glassdoor, Astra DB, Gemini scoring) that must be deleted and
would confuse implementation. We take the *library* (`python-jobspy`) and write the rest.
You may consult these repos for reference on selectors and endpoint shapes:
- `speedyapply/JobSpy` — the dependency we use
- `tomar-ayush/jobs-scrapper` — reference for ATS collector patterns
- `spinlud/py-linkedin-jobs-scraper` — reference for the LinkedIn `f_C` company filter

---

## 1. Architecture

```
DISCOVERY     seed ATS slug index  +  slug harvesting from every apply URL seen
                     |
COLLECTION    unstop · yc · linkedin_guest · ats · internshala · gmail_alerts · watchers
                     |
NORMALIZE     one schema, stable ids
                     |
DEDUPE        cross-source merge; prefer direct-ATS link over job-board link
                     |
FILTER        job-level hard gates  ->  company-level gates
                     |
SCORE         rule-based weights from YAML
                     |
STATE         SQLite (seen jobs · known slugs · applied log)
                     |
DIGEST        email / Telegram: top N + borderline N + watcher events
```

Key design points, do not deviate without flagging:
- **Filter at job level, not company level.** We fetch everything a source gives and
  reject postings. We do not require a pre-written list of companies.
- **ATS is the exception** and is per-company by construction (every endpoint takes a
  slug). Hence the discovery module: it finds slugs so the user never writes them.
- **Storage is a sidecar, not a pipeline stage.** Dedupe reads it; digest writes to it.
  Never reprocess history on a run.
- **Watcher events bypass scoring.** A consulting careers page changing is an event, not
  a job posting. It goes straight to the digest.

---

## 2. Target file layout

```
internfinder/
  pyproject.toml
  README.md
  .env.example
  .github/workflows/run.yml
  config/
    sources.yaml          # per-source enable flags, query terms, rate limits
    roles.yaml            # role-family keyword dictionaries
    filters.yaml          # hard gates
    weights.yaml          # scoring weights
    watchers.yaml         # consulting career page URLs
    seeds/
      ats_slugs.yaml      # seed slug index (populated in Phase 3)
  internfinder/
    __init__.py
    models.py             # JobPosting, Company, WatcherEvent dataclasses
    config.py             # typed config loader
    db.py                 # SQLite schema + accessors
    http.py               # shared session: retries, backoff, UA, polite rate limiting
    pipeline.py           # orchestrator: collect -> normalize -> dedupe -> filter -> score -> store -> digest
    collectors/
      base.py             # Collector ABC
      unstop.py
      yc.py
      linkedin_guest.py
      ats.py
      internshala.py
      gmail_alerts.py
      watchers.py
    discovery/
      slug_index.py       # load/merge/persist known ATS slugs
      harvester.py        # extract slugs from apply URLs
    processing/
      normalize.py
      dedupe.py
      filters.py
      scorer.py
    delivery/
      digest.py
      email_sender.py
      telegram_sender.py
  tests/
    ...                   # one test module per collector + processing unit
  data/
    state.db              # SQLite, committed to repo (this is intentional)
```

---

## 3. Canonical data model

`models.py` — implement with dataclasses, keep it flat and boring.

```python
@dataclass
class JobPosting:
    id: str                 # f"{source}:{source_id}"  stable across runs
    source: str             # unstop | yc | linkedin | ats:greenhouse | ...
    source_id: str
    title: str
    company: str
    company_slug: str | None
    location: str | None
    is_remote: bool
    url: str                # canonical public posting URL
    apply_url: str | None   # may differ; used by the slug harvester
    description: str | None
    posted_at: datetime | None
    first_seen_at: datetime
    # enrichment, nullable
    stipend_text: str | None
    eligibility_text: str | None
    yc_batch: str | None
    team_size: int | None
    applicant_count: int | None
    # pipeline outputs
    role_family: str | None
    score: int | None
    score_reasons: list[str]
```

`WatcherEvent`: `url`, `label`, `content_hash`, `changed_at`, `diff_summary`.

---

## 4. Phases

### PHASE 1 — Scaffold, config, storage, HTTP layer

**Goal:** an installable, testable, empty-but-runnable skeleton.

Tasks:
1. `pyproject.toml`. Python >= 3.11. Deps: `python-jobspy`, `httpx`, `beautifulsoup4`,
   `lxml`, `pyyaml`, `python-dateutil`, `rapidfuzz`, `google-api-python-client`,
   `google-auth-oauthlib`, `tenacity`. Dev: `pytest`, `pytest-httpx`, `ruff`.
2. `models.py` per section 3.
3. `config.py` — load all YAML in `config/` into typed objects. Fail loudly with a clear
   message on a missing or malformed key. Never silently default.
4. `db.py` — SQLite schema plus accessor functions. Tables:
   - `jobs` — full JobPosting columns, PK `id`, index on `first_seen_at`, `company_slug`
   - `known_slugs` — `(ats, slug)` PK, `discovered_at`, `discovered_from`, `last_polled_at`,
     `poll_tier` (`hot`|`warm`|`cold`), `consecutive_failures`, `job_count_last_run`
   - `watcher_state` — `url` PK, `content_hash`, `last_checked_at`
   - `applied` — `job_id` PK, `applied_at`, `notes`  (written by the human, not the engine)
   - `runs` — run log: `started_at`, `finished_at`, per-source counts, errors JSON
   Use `CREATE TABLE IF NOT EXISTS`; write an idempotent `init_db()`.
5. `http.py` — one shared `httpx.Client`. Realistic browser User-Agent. `tenacity` retry
   on 429/5xx with exponential backoff. A simple per-host rate limiter (min interval
   between requests, configurable in `sources.yaml`). All collectors MUST use this.
6. `collectors/base.py` — `Collector` ABC with `name: str` and
   `collect(self, cfg, db) -> list[JobPosting]`. A collector that raises must not kill the
   run; the orchestrator catches, logs to `runs.errors`, and continues with other sources.
7. Write the config YAMLs with real starting content:
   - `roles.yaml`:
     ```yaml
     product_mgmt: [product manager, product management, apm, associate product, product intern, product trainee]
     product_analyst: [product analyst, business analyst, data analyst, business operations, bizops, analytics]
     growth: [growth, growth marketing, performance marketing, user acquisition, demand generation, growth intern]
     strategy: [strategy, strategic initiatives, founder's office, founders office, chief of staff, consultant, consulting]
     ```
   - `filters.yaml`:
     ```yaml
     max_posting_age_days: 14
     max_years_experience: 2
     allowed_locations: [india, bengaluru, bangalore, gurgaon, gurugram, delhi, noida, mumbai, pune, hyderabad, chennai, kolkata, remote, work from home]
     require_intern_signal: true          # title or JD must signal intern/trainee/internship
     seniority_blocklist: [senior, sr., lead, principal, staff, manager, head of, director, vp, architect]
     title_blocklist: [software engineer, sde, backend, frontend, devops, sales executive, bdm, telecaller, field sales]
     company_blocklist_keywords: [staffing, manpower, recruitment, consultancy services, hr solutions, placement services]
     ```
   - `weights.yaml`:
     ```yaml
     role_family_match: 25
     intern_or_trainee: 20
     batch_2028_mentioned: 15
     under_10_applicants: 15
     direct_ats_link: 10
     yc_company: 10
     posted_within_48h: 10
     company_in_targets: 40
     sector_match: 8
     team_size_in_band: 5
     mass_hiring_signal: -20
     unpaid: -30
     digest_top_threshold: 50
     digest_borderline_range: [20, 49]
     ```

**Acceptance:** `pip install -e .` succeeds. `pytest` passes (tests may be trivial).
`python -m internfinder.pipeline --init-db` creates `data/state.db` with all tables.
`--dry-run` with zero collectors enabled completes and writes a row to `runs`.

---

### PHASE 2 — The two fully automatic sources: Unstop and YC

**Goal:** real data flowing, with no company list and no credentials.

**`collectors/unstop.py`**
- Public JSON, no auth, no browser, no proxy. robots.txt permits `/api/public/`.
- Endpoints:
  - browse: `GET https://unstop.com/api/public/opportunity/search-new`
  - keyword: `GET https://unstop.com/api/get-global-search-data`
  - detail: `GET https://unstop.com/api/public/competition/{id}`
- Paginate the browse endpoint. Request `opportunity_type` for jobs and internships.
  Also collect competitions/hackathons only if `sources.yaml` enables it (default: off —
  the user wants internships).
- Map Unstop's structured `eligibility` field into `eligibility_text`. **Do not** ask an
  LLM to infer eligibility; Unstop publishes it, parse it.
- Canonical URL is the `/jobs/...` or `/o/...` public URL.
- Be polite: respect the rate limiter, cap pages per run from config.

**`collectors/yc.py`**
- Use `workatastartup.com`, **not** `ycombinator.com/jobs`. The latter is one
  un-paginated list of roughly 20 jobs — the whole board — while workatastartup carries
  1,000+. This matters.
- Read the public endpoints that power the site (company list + current jobs). No API key.
- Capture `yc_batch`, `team_size`, salary/equity text, visa text, and the apply URL.
- Filter at collection time only on what the source gives cheaply (location/remote); leave
  role filtering to the filter stage so logic lives in one place.

**Acceptance:** each collector returns >0 postings against the live endpoints.
`tests/` includes recorded-fixture tests (use `pytest-httpx`) so the suite runs offline.
Unstop and YC rows land in `jobs` with correct `id` format and no duplicates on rerun.

---

### PHASE 3 — Discovery engine + ATS collector

**Goal:** the system learns which companies exist. This is the phase that makes it an
engine rather than a watcher. The user must never hand-write a company list.

**Why this phase exists:** every ATS endpoint is per-company by construction —
`boards-api.greenhouse.io/v1/boards/{slug}/jobs`,
`api.lever.co/v0/postings/{slug}?mode=json`,
`api.ashbyhq.com/posting-api/job-board/{slug}`,
Workday via `POST {host}/wday/cxs/{tenant}/{site}/jobs`.
There is no global "search all Greenhouse boards" endpoint. So we build a slug database.

**`discovery/slug_index.py`**
- Load `config/seeds/ats_slugs.yaml` and merge into the `known_slugs` table (idempotent).
- Seed it: find a public, freely available list of Greenhouse/Lever/Ashby board slugs
  (crowdsourced GitHub lists exist; several thousand boards are publicly indexed). Commit
  a seed file of whatever you can legitimately obtain for free. **Do not** pay for or
  scrape a vendor's proprietary index. If you cannot find a free seed list, start with an
  empty seed and rely entirely on the harvester — say so clearly in your report.
- Maintain `poll_tier`:
  - `hot` — produced a matching posting in the last 30 days → poll every run
  - `warm` — known good board, no recent match → poll daily
  - `cold` — long tail, or 3+ consecutive failures → poll weekly
  Auto-promote and demote based on results. This is load management: polling thousands of
  slugs every run will blow the GitHub Actions time budget.
- Retire a slug after N consecutive 404s (configurable, default 5).

**`discovery/harvester.py`** — the self-expanding loop, and the most valuable 40 lines here.
- After every run, scan all collected `apply_url` and `url` values with regexes for:
  - `boards.greenhouse.io/(?P<slug>[\w-]+)` and `job-boards.greenhouse.io/(?P<slug>[\w-]+)`
  - `jobs.lever.co/(?P<slug>[\w-]+)` and `jobs.eu.lever.co/...`
  - `jobs.ashbyhq.com/(?P<slug>[\w-]+)`
  - `(?P<host>[\w.-]*myworkdayjobs\.com)/.../(?P<tenant>[\w-]+)/(?P<site>[\w-]+)`
  - `apply.workable.com/(?P<slug>[\w-]+)`, `smartrecruiters.com/(?P<slug>[\w-]+)`
- Insert new slugs into `known_slugs` with `discovered_from = <job id>`, tier `warm`.
- Effect: a LinkedIn or Unstop posting that links to a Greenhouse board gives us that
  company's **entire** board forever, including roles never posted to a job board. The
  slug database compounds week over week.

**`collectors/ats.py`**
- One normalized reader per provider, selected by the `ats` column. Keyless GET (POST for
  Workday). No proxies.
- Query only slugs due per their tier. Record `job_count_last_run` and failures.
- Mark these postings `direct_ats_link = True` — they score a bonus, because applying on
  the company's own form beats a job-board redirect.

**Acceptance:** `known_slugs` is populated. A run polls the due subset and returns
postings. Harvester demonstrably adds at least one new slug when fed a fixture set of
Unstop/LinkedIn postings containing a Greenhouse or Lever apply URL. Tiering keeps a full
run under 10 minutes.

---

### PHASE 4 — LinkedIn, Internshala, Gmail alerts, consulting watchers

**`collectors/linkedin_guest.py`**
- **Logged out only.** Endpoint:
  `GET https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search`
  with `keywords`, `location`, `geoId`, `f_TPR`, `start` (page offset, increment by 25).
- Parse `div.base-card`; title from `h3.base-search-card__title`, company from
  `h4.base-search-card__subtitle a`. Keep selectors in one module-level constant block so
  they are trivial to fix when LinkedIn changes them.
- **Parameters that actually work** (verified late 2026): `keywords`, `f_TPR` (date
  posted), `f_AL=true` (Easy Apply), `f_EA=true` (under 10 applicants), and `geoId`.
  **`sortBy=DD`, `f_E` (experience level) and `f_JT` (job type) do nothing** — do not
  build logic that depends on them. Encode seniority/intern intent in `keywords` instead.
  Also note LinkedIn's AI search treats `f_TPR=r3600` as 24 hours, so do not advertise an
  hourly window.
- `f_EA=true` is the highest-value filter for this user — it surfaces postings before the
  applicant pileup. Run it as a separate query pass, not just a flag.
- `geoId` for India is `102713980`; add city-level geoIds in config. `geoId` does the real
  filtering; the `location` text is cosmetic.
- Run **one query per role family**, not one mega-boolean — LinkedIn's relevance ranking
  degrades on long boolean strings, and separate queries tell us which family produced
  which hit.
- Optional company-targeted pass using `f_C=<comma-separated company ids>`: keep the code
  path, drive it from any company ids present in the DB, but it must be optional. The
  system must work with zero company ids known.
- Also wire `python-jobspy` as an alternative/secondary LinkedIn+Indeed reader behind the
  same Collector interface, config-selectable. Do not write our own Indeed parser.

**`collectors/internshala.py`** — plain HTML, no WAF. Standard requests + BeautifulSoup.

**`collectors/gmail_alerts.py`** — the zero-risk LinkedIn channel, and genuinely important.
- The user sets up LinkedIn job alerts (LinkedIn permits a maximum of 20 alerts per
  member, daily or weekly) and a Gmail filter putting them under a label.
- Read that label via the Gmail API (read-only scope), parse job cards out of the alert
  emails, emit postings. Also catches Naukri/Foundit/Instahyre alert emails, which is how
  we get Naukri data without scraping it.
- Mark messages processed (store message ids in SQLite; do not modify the mailbox).
- OAuth: document the one-time local flow in README; store the refresh token as a GitHub
  Actions secret. Degrade gracefully — if credentials are absent, log and skip.

**`collectors/watchers.py`** — consulting deadline detection.
- `config/watchers.yaml` lists ~15 tier-1/tier-2 firm career/deadline pages.
- Fetch, strip volatile markup (scripts, csrf tokens, timestamps), hash the meaningful
  text, compare with `watcher_state`, emit a `WatcherEvent` on change with a short diff.
- **These never enter scoring.** They go straight to a separate digest section.
- Why this matters for this user: as a 2028 graduate the live cycle is **summer 2028**,
  opening around spring 2027, and tier-2 deadlines cluster in January (L.E.K., OC&C,
  Roland Berger early Jan; McKinsey, Oliver Wyman mid-Jan; BCG late Jan, based on the
  2027 cycle). Nothing but change-detection catches these, because the roles never appear
  on a job board.

**Acceptance:** each collector returns data or degrades cleanly when credentials are
missing. A watcher run on an unchanged page emits no event; on a mutated fixture it emits
exactly one.

---

### PHASE 5 — Normalize, dedupe, filter, score

**`processing/normalize.py`**
- Every collector output → canonical `JobPosting`. Normalize company names (lowercase,
  strip Pvt/Ltd/Inc/Technologies, collapse whitespace) into a `company_norm` used for
  matching. Parse relative dates ("3 days ago") into real datetimes. Extract years of
  experience from the JD with a regex over patterns like `(\d+)\+?\s*years?`.

**`processing/dedupe.py`**
- Exact dedupe on `id`.
- Cross-source merge on `(company_norm, fuzzy_title, location_norm)` using `rapidfuzz`
  with a tuned threshold (start at 88, make it config).
- **Link preference on merge: direct ATS > company careers page > Unstop/YC > LinkedIn.**
  The merged record keeps the best apply path. This is the single most useful thing dedupe
  does for the user.
- Merge, don't drop: union the enrichment fields across duplicates.

**`processing/filters.py`** — two ordered stages, both pure functions.
1. *Job-level hard gates* (reject, don't score): posting age, seniority blocklist, title
   blocklist, extracted years > max, location not allowed, no intern signal.
2. *Company-level gates*: company blocklist keywords (kills staffing shops — this one rule
   removes most of the noise in Indian internship feeds), geography, and for YC rows the
   batch recency and team-size band.
   Then *boosts*: sector match, has public ATS, team size in band.
   Company attributes come from what sources already give us. Do not invent a company
   enrichment step; there is no free source for it.

**`processing/scorer.py`**
- Single pure function `score(job, weights) -> (int, list[str])`. Weights from
  `weights.yaml`. Every added point appends a human-readable reason string — the reasons
  go into the digest so the user can see *why* something ranked, and tune the YAML.
- `company_in_targets` (+40) applies when the company is in the hot tier or an
  explicitly-marked targets list. It must be optional; with no targets the system still
  ranks sensibly.
- **No LLM call anywhere in this module.**

**Acceptance:** golden-file tests. Given a fixture set of ~40 postings covering SDE roles,
senior roles, staffing spam, a real product internship, a YC growth role and a duplicate
across two sources, the pipeline outputs exactly the expected survivors, in the expected
order, with the expected reason strings.

---

### PHASE 6 — Digest, scheduling, hardening

**`delivery/digest.py`**
- Three sections: **Top** (score ≥ `digest_top_threshold`), **Borderline** (in
  `digest_borderline_range` — capped at 10, this is the human's semantic-match escape
  hatch and the feedback loop for growing `roles.yaml`), and **Watcher events**.
- Each item: title, company, location, score, reason strings, posting age, best apply URL.
- Only items whose `first_seen_at` is from this run. Never resend.

**`delivery/email_sender.py`** — SMTP via Gmail app password, config-driven.
**`delivery/telegram_sender.py`** — bot token + chat id. Either or both, from config.

**`.github/workflows/run.yml`**
- Cron 3× daily. `workflow_dispatch` for manual runs.
- Secrets: Gmail OAuth refresh token, SMTP password, Telegram token/chat id.
- **Commit `data/state.db` back to the repo after each run** — this is how state persists
  on free tier with no database server. Use a bot commit, and handle the no-change case
  without a failing step.
- Upload the run log as an artifact. Set a job timeout (20 min) so a hung source can't
  burn the free-tier budget.

**Hardening**
- Per-source failure isolation (already in base) — a dead source must never stop a run.
- `runs` table row every run with per-source counts; print a one-line summary to the job log.
- `--dry-run` (collect and score, write nothing, print digest to stdout) and
  `--only <collector>` flags for debugging.
- `README.md`: one-time setup (Gmail OAuth, LinkedIn's 20 alerts, secrets), how to tune
  `weights.yaml` and `roles.yaml`, and how to read the digest.

**Acceptance:** a full live run end-to-end produces a digest with real postings.
A second run immediately after produces an empty or near-empty digest (dedupe + state work).
Workflow succeeds on GitHub Actions and the state commit lands.

---

## 5. Working agreement

- **Phase gate:** finish a phase, run its acceptance checks, report pass/fail per check,
  then stop and wait before the next phase.
- **Tests before implementation** for the processing modules (Phase 5 especially) — the
  filter and scorer logic is where silent bugs hide and where the user's whole outcome lives.
- **Record fixtures** for every live endpoint on first successful call, so the suite runs
  offline and a site change produces a failing test rather than a silent empty digest.
- **Selectors and endpoints in named constants**, one block per collector. These rot; make
  them easy to find and fix.
- **No new dependency** without saying why in your report.
- If a source turns out to be blocked, changed, or gone: do not add proxies, do not add a
  paid service, do not try harder. Report it, disable that collector in config, continue.
- If any instruction here conflicts with what you find in reality, **stop and report the
  conflict** rather than silently redesigning. In particular: if the LinkedIn guest
  endpoint has changed shape, say so — do not fall back to an authenticated session.

## 6. Explicit non-goals

Multi-user support. Authentication for other people. Auto-apply or form filling. Resume
tailoring or generation. A web UI. Naukri scraping. Paid proxies or scraping APIs. LLM
scoring. Anything that requires a server that stays on.
