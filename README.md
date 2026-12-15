# internfinder

A single-user internship discovery engine. It runs unattended on the GitHub Actions free
tier, three times a day, and sends one digest of new, ranked internships (product, analytics,
growth, strategy / founder's office, in India or remote), plus alerts when a consulting
careers page changes.

It **discovers and ranks**. It never applies for you, never logs into LinkedIn, and uses no
paid services and no LLMs. Scoring is plain rules in YAML that you can read and tune.

```
collect (unstop · yc · linkedin guest · ATS boards · internshala · gmail alerts · watchers)
  -> normalize -> dedupe (best apply link wins) -> filter -> score -> SQLite -> digest
```

## Sources

| Source | How | Notes |
|---|---|---|
| Unstop | public JSON API | eligibility (batch years) parsed from Unstop's own field |
| YC | public `ycombinator.com/jobs` role × location pages | `workatastartup.com` returns HTTP 406 to non-browser clients, so it isn't used |
| ATS boards | Greenhouse, Lever, Ashby, Workable, SmartRecruiters, Workday | ~3,900 seed boards plus every board the harvester discovers |
| LinkedIn | logged-out guest endpoint only | one query per role family, plus an "under 10 applicants" (`f_EA`) pass |
| Internshala | category listing pages | robots.txt-compliant |
| Gmail alerts | Gmail API, read-only | your LinkedIn / Naukri / Foundit / Instahyre alert emails |
| Watchers | change detection on ~140 consulting careers pages | never scored; alerts only on hiring-related changes |

**The discovery loop:** every apply URL seen anywhere is scanned for an ATS board. One
LinkedIn posting that links to `boards.greenhouse.io/acme` adds Acme's whole board, including
roles never posted to a job board. Boards are polled by tier: `hot` (a relevant posting in the
last 30 days) every run, `warm` daily, `cold` weekly. A board is retired after 5 consecutive 404s.

## One-time setup

1. **Fork / push this repo to GitHub.** Under *Settings → Actions → General → Workflow
   permissions*, choose **Read and write**. The workflow commits `data/state.db` back after
   each run; that file is the database.
2. **Digest delivery.** Set up one or both of these. Add the values as repo secrets
   (*Settings → Secrets and variables → Actions*):
   - Email: `SMTP_USER` (your Gmail address), `SMTP_PASSWORD` (a
     [Gmail app password](https://myaccount.google.com/apppasswords), not your real
     password), `DIGEST_EMAIL_TO`.
   - Telegram: create a bot with @BotFather, then add `TELEGRAM_BOT_TOKEN`. Send the bot a
     message, read your chat id from `https://api.telegram.org/bot<TOKEN>/getUpdates`, and add
     it as `TELEGRAM_CHAT_ID`.
3. **LinkedIn job alerts (recommended; this channel can't put your account at risk).**
   LinkedIn allows up to **20 alerts** per member. Create them while logged in as yourself,
   e.g. one per role family × city: "product management intern – Bengaluru", "growth intern –
   India", "founder's office intern", "business analyst intern – remote", and so on. Use daily
   frequency. Do the same on Naukri / Foundit / Instahyre if you use them.
   In Gmail, create a filter (from `jobalerts-noreply@linkedin.com`, Naukri's alert address,
   etc.) that applies the label **`job-alerts`**.
4. **Gmail API (read-only), for step 3.**
   1. In [Google Cloud console](https://console.cloud.google.com/): create a project, then
      enable the **Gmail API**.
   2. Under *OAuth consent screen*: choose External and add yourself as a test user.
      Then go to *Credentials → Create OAuth client ID → Desktop app* and download the JSON.
   3. Locally: `pip install -e . && python scripts/gmail_auth.py path/to/client_secret.json`
   4. Add the three printed values as secrets: `GMAIL_CLIENT_ID`, `GMAIL_CLIENT_SECRET`,
      `GMAIL_REFRESH_TOKEN`.

   If these secrets are missing, the Gmail collector logs a line and skips. Nothing breaks.

   Note: while the consent screen is in "Testing" mode, Google expires refresh tokens after
   7 days. To avoid that, publish the app (it stays private to you; no verification is needed
   for your own account), or re-run step 3 when the token expires.
5. Run it once by hand: *Actions → internfinder → Run workflow*.

## Running locally

```bash
python -m venv .venv && .venv/Scripts/activate      # or source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env                                # optional: fill in secrets
python -m internfinder.pipeline --init-db
python -m internfinder.pipeline --dry-run           # collect + score, write nothing, print digest
python -m internfinder.pipeline --only internshala  # debug one source (ignores enabled flags)
python -m internfinder.pipeline --no-send           # store state, skip delivery
pytest                                              # offline; uses recorded fixtures
```

Before pushing code, run `python scripts/preflight.py`. It runs lint, all tests (including
real-git rehearsals of every way saving `state.db` can fail), the config loader and a size
check, and ends with `SAFE TO PUSH` or the list of what failed. The `tests` workflow runs the
same suite on GitHub for every code push.

Notes on Actions:
- **"Re-run" on an old run reuses that run's old code and workflow.** After pushing a fix,
  start a new run (*Run workflow*) instead.
- Don't commit `data/state.db` yourself; it is the bot's file. Use `git add <files>`, not
  `git add -A`. If you do commit it by accident, the bot's copy still wins on the next run.
- The database stores only postings that passed the filters (rejected ones are re-filtered
  each run), descriptions are cut to 300 characters, and rows older than 45 days are pruned.
  It stays at a few MB, far below GitHub's 100 MB file limit.

`--only` accepts: `unstop, yc, ats, linkedin_guest, internshala, gmail_alerts, watchers`.

## Reading the digest

```
[103] Product Management Intern — Kitepay
    Bengaluru, India · 40h ago · ats:greenhouse · INR 40000 monthly · student batches: 2027, 2028
    why: +25 role family: product_mgmt; +20 intern/trainee in title; +15 batch 2028 mentioned; ...
    https://boards.greenhouse.io/kitepay/jobs/11
```

- **Top**: score ≥ `digest_top_threshold` (50). Apply to these.
- **Borderline**: score in `digest_borderline_range` (20–49), capped at 10. These are
  postings the keyword rules weren't sure about. If you keep seeing good ones here, add their
  words to `roles.yaml`. That's the feedback loop.
- **Watcher events**: a watched consulting careers page changed, with a short diff. Open the
  page and check whether applications opened. These never go through scoring.
- The link is always the best apply path. When the same job was seen on several sources, the
  company's own ATS form wins over Unstop/YC/Internshala, which win over LinkedIn.
- Each job is sent once. Later runs skip anything already delivered, matched by id or by
  fuzzy company + title + location.

To mark something as applied (it will then never resurface):
```bash
sqlite3 data/state.db "INSERT INTO applied VALUES ('unstop:1858151', datetime('now'), 'applied via site')"
```

## Tuning

All tuning lives in `config/`. No code changes are needed.

- `roles.yaml`: keyword lists per role family. A posting whose title contains any of the
  keywords gets `role_family_match`. Matching uses whole words and tolerates "-s" / "-ship"
  suffixes ("product intern" matches "Product Internship").
- `weights.yaml`: points per signal, digest thresholds, and an optional `targets:` list of
  companies you especially want (+40). With no targets, ranking still works. Companies whose
  ATS board is `hot` count as targets automatically.
- `filters.yaml`: hard gates applied before scoring: max posting age, max years of
  experience, allowed locations, seniority / title / staffing-company blocklists, YC batch
  recency, team-size band.
- `sources.yaml`: per-source enable flags, query terms, page caps, per-host rate limits, ATS
  tier intervals, and the dedupe fuzzy threshold (88).
- `consulting_firms.yaml`: ~215 consulting firms with India presence (MBB, Big 4, tier-2
  strategy, specialists, India-based, analytics, pharma, research, impact, infra, finance).
  After editing it, run `python scripts/discover_watchers.py`: it finds each firm's careers /
  students page (honest bot UA, robots.txt respected) and regenerates `watchers.yaml`.
- `watchers.yaml` (generated): the pages watched. The comment at the top lists the firms
  that refuse automated requests or have JavaScript-only careers portals. Check those by
  hand; tier-2 deadlines cluster in December-January. A page change only alerts you when the
  changed lines mention hiring (internship, students, campus, apply, deadline, ...).
- `seeds/ats_slugs.yaml`: regenerate with `python scripts/build_seed.py` (public
  SimplifyJobs lists on GitHub).

Every point in a score shows up as a reason string in the digest. If something ranked oddly,
the reason strings tell you which rule to change.

## Hard rules (by design)

- Never submits applications.
- Never logs into LinkedIn: no cookies, no session; only the public guest endpoint and your
  own alert emails.
- No paid services, proxies, or LLM calls. Scoring is deterministic.
- Naukri is not scraped. Its alert emails arrive through the Gmail collector.
- A blocked source is reported and disabled, not worked around.
