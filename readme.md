# App Review Insight Analyser

An AI-powered pipeline that turns raw app-store reviews into **cited, verified, PM-ready product insights** — with every claim traceable back to the specific user reviews that support it.

Point it at any app in its registry, pick a date range, and it scrapes reviews from both Google Play and the Apple App Store, classifies every review, synthesizes them into ranked actionables across three tracks (Issues, Feature Requests, What's Working), verifies every citation with an independent LLM judge, and presents it all in an interactive dashboard — with email delivery built in.

## Key Features

- **Dual-store scraping** — Google Play + Apple App Store, by app and date range, with coverage tracking so already-scraped ranges are never re-fetched
- **Per-review classification (Task 1)** — every review gets a category (app-specific taxonomy, auto-bootstrapped per app), severity (High/Medium/Low), sentiment, and a short summary
- **Three-track synthesis (Task 2)** — Issues (severity- and frequency-gated), Feature Requests (volume-gated at 5% of reviews), and What's Working (positive-signal themes), each producing ranked actionables citing specific supporting reviews
- **Groundedness verification** — an independent LLM-as-judge (deliberately a *different* model from the generator, to avoid self-preference bias) checks every single citation individually, per-citation rather than holistically
- **Three-tier trust disposal** — every actionable is marked clean, *minor note* (≥80% of citations verified), or **NEEDS REVIEW**, with the specific failed citations named; items with zero verified support are excluded rather than shown
- **Full evidence transparency** — every actionable expands to show the complete raw text of every cited review, each marked ✓/✗ by the judge
- **Interactive dashboard** — review counts, sample average rating, platform split, rating distribution, sentiment breakdown, and category distribution
- **HTML email reports** — the full report, styled and chart-inclusive, sent to any address
- **Operational hardening** — multi-key API fallback, rate limiting (5 runs per rolling 24h), retry with input reordering (never temperature — reproducibility is preserved), and honest technical-failure surfacing distinct from "nothing found"

## Architecture

```
                        ┌─────────────────────────┐
                        │   Streamlit Front End    │
                        │  (app.py — dashboard,    │
                        │  tiles, dialogs, email)  │
                        └───────────┬─────────────┘
                                    │
                        ┌───────────▼─────────────┐
                        │    pipeline_runner.py    │
                        │   (orchestration layer)  │
                        └───────────┬─────────────┘
              ┌─────────────────────┼─────────────────────┐
              ▼                     ▼                     ▼
   ┌──────────────────┐  ┌──────────────────┐  ┌──────────────────────┐
   │     SCRAPING     │  │  TASK 1: CLASSIFY │  │  TASK 2: SYNTHESIZE  │
   │ Google Play +    │─▶│  per-review:      │─▶│  3 tracks, each:     │
   │ App Store (RSS)  │  │  category,        │  │  pool filter →       │
   │ + coverage skip  │  │  severity,        │  │  LLM synthesis →     │
   └──────────────────┘  │  sentiment,       │  │  citation validation │
                         │  summary          │  │  → groundedness      │
                         └──────────────────┘  │  judging (per-       │
                                               │  citation, separate  │
                                               │  judge model)        │
                                               └──────────────────────┘
                                    │
                        ┌───────────▼─────────────┐
                        │    SQLite (reviews.db)   │
                        │  reviews, app_registry,  │
                        │  coverage, rate limits   │
                        └─────────────────────────┘
```

**Design principles applied throughout:**
- Deterministic logic lives in code, not the model — ranking, filtering, severity overrides, and verdict aggregation are all computed, never delegated to LLM judgment
- The groundedness judge is always a different model from the generator (self-preference bias avoidance), evaluates each citation independently (halo-effect avoidance), and its verdicts are aggregated in code
- Empty results and technical failures are always distinguished — a parse failure is never silently shown as "no issues found"
- `temperature=0` everywhere, no exceptions — retries vary input ordering (seeded, reproducible), never generation randomness

## Project Structure

| File | Role |
|---|---|
| `app.py` | Streamlit UI: sidebar controls, dashboard, tiles + dialogs, email section |
| `pipeline_runner.py` | End-to-end orchestration: scrape → classify → synthesize → judge |
| `scrape_and_store.py` | Google Play scraper (via `google-play-scraper`) |
| `scrape_appstore_rss.py` | Apple App Store scraper (public RSS feed, via `requests`) |
| `scrape_coverage.py` | Tracks scraped app+date ranges; skips redundant re-scraping |
| `classify_task1.py` | Task 1: taxonomy bootstrap + per-review classification |
| `fetch_task2_pools.py` | Pool construction and gating rules for all three Task 2 tracks |
| `synthesize_issues.py` | Track 1 synthesis (severity/frequency-gated issues) |
| `synthesize_feature_requests.py` | Track 2 synthesis (5% volume gate) |
| `synthesize_working.py` | Track 3 synthesis (positive themes) |
| `check_groundedness.py` | Per-citation LLM-as-judge verification + disposal tiers |
| `task2_common.py` | Shared: API clients, multi-key fallback, JSON extraction, citation validation |
| `rate_limiter.py` | Global 5-runs-per-24h cap (env-overridable for local dev) |
| `email_sender.py` | HTML report generation + Gmail SMTP delivery |

## Models & APIs Used

| Purpose | Model | Provider |
|---|---|---|
| Task 1: taxonomy bootstrap + classification | `llama-3.3-70b-versatile` | Groq |
| Task 2: synthesis (all three tracks) | `gemini-3.5-flash` | Google AI Studio |
| Task 2: groundedness judge (all tracks) | `gpt-oss-120b` | Groq |

Plus: `google-play-scraper` (Play Store), Apple's public RSS review feed (App Store), Gmail SMTP (email delivery).

## Evaluation: How We Tested and Chose Models

This project treated evaluation as a first-class deliverable, not an afterthought — every model decision below is backed by measured comparisons on real data (two real apps: Zerodha and GooglePay, 547 and 675 reviews respectively).

### Task 1 (Classification)

Built a human-labeled ground-truth eval set (100 Zerodha + 50 GooglePay reviews, independently labeled before seeing any model output) and ran 8 tracked evaluation rounds across 4 candidate models, changing one variable at a time. Final locked model — `llama-3.3-70b-versatile`:

| App | Category | Severity (exact) | Severity (±1 tier) | Sentiment |
|---|---|---|---|---|
| Zerodha | 80% | 76% | 96% | 88% |
| GooglePay | 76% | 86% | 96% | 82% |

Notable decisions along the way: `gpt-oss-120b` scored *higher* on category (85-86%) but *worse* on severity — and severity is the metric that gates downstream prioritization, so the better-category model was rejected. `gemini-3.5-flash` was ruled out for Task 1 on operational grounds (its free-tier daily quota can't cover Task 1's per-run call volume) — a reminder that model choice is a product decision, not just a leaderboard read.

### Task 2 (Synthesis) — LLM-as-Judge Groundedness

Every synthesized actionable's citations are verified per-citation by an independent judge model. Two metrics, both tracked:
- **Actionable-level**: % of actionables with zero flagged citations (drives what's shown clean vs. flagged)
- **Citation-level**: % of individual citations verified correct (the granular quality signal)

Final judge-controlled comparison (same judge, `gpt-oss-120b`, on both sides, both apps) — citation-level accuracy for the chosen generator `gemini-3.5-flash`:

| Track | Zerodha | GooglePay |
|---|---|---|
| Issues | 97.6% | 86.7% |
| Feature Requests | 100% | N/A (volume gate not met — correct behavior) |
| What's Working | 85.7% | 91.7% |

Judging methodology lessons applied (each one discovered empirically during this project, then verified against the LLM-judge literature):
- **Per-citation judging, never holistic** — a holistic judge was tested and demonstrably missed one bad citation diluted among nine good ones (the halo effect, reproduced empirically)
- **Judge ≠ generator, always** — a judge/generator collision was caught mid-project and directly measured: the self-judging setup missed 2 real citation problems an independent judge caught immediately
- **Citation existence validation in code** — every cited review ID is checked against the database; a fabricated (hallucinated) ID was caught this way that content-level judging alone would never have detected

### North-Star Metric

Beyond groundedness (which checks *truthfulness*), the project's north star measures *representational fidelity*: **is each actionable a fair, accurate, reasonably complete representation of its full underlying review pool?** — audited by reading every cited review against every actionable, plus a completeness scan of the never-cited pool for missed themes. Result: 80% (Zerodha), 80% (GooglePay), with test-retest reliability checked on the Zerodha batch.

## Installation

```bash
# 1. Clone
git clone <repo-url>
cd <repo-folder>

# 2. Install dependencies
pip install -r requirements.txt

# 3. Configure environment (see below)
cp .env.example .env   # or create .env manually

# 4. Run
python3 -m streamlit run app.py
```

### Environment Variables (`.env`)

```
GROQ_API_KEY=your-groq-key            # required — Task 1 + groundedness judge
GROQ_API_KEY_2=optional-second-key    # optional — automatic fallback on rate limits
GEMINI_API_KEY=your-gemini-key        # required — Task 2 synthesis
GEMINI_API_KEY_2=optional-second-key  # optional — automatic fallback
GMAIL_SENDER_EMAIL=sender@gmail.com   # required for email reports
GMAIL_APP_PASSWORD=xxxxxxxxxxxxxxxx   # Gmail App Password (not your account password;
                                      # requires 2-Step Verification enabled)
DEV_RUN_LIMIT=15                      # optional — raises the 5/day rate cap for local dev only
```

Get keys: [Groq Console](https://console.groq.com) · [Google AI Studio](https://aistudio.google.com) · [Gmail App Passwords](https://myaccount.google.com/apppasswords)

## Technology Stack

- **Python 3.9+**
- **Streamlit** — UI, dashboard, dialogs, deployment (Streamlit Community Cloud)
- **SQLite** — all storage (reviews, registry, coverage, rate limits)
- **Altair + Pandas** — dashboard charts
- **Groq API + Google AI Studio** — LLM inference (OpenAI-compatible clients)
- **google-play-scraper / Apple RSS** — review ingestion
- **smtplib (Gmail SMTP)** — email delivery

## Known Limitations

- **No data persistence across restarts on Streamlit Community Cloud** — the free tier runs in a temporary container; each session scrapes fresh. Accepted deliberately for demo scope; the migration path (external Postgres) is understood but out of current scope.
- **Rate-limited by design** — 5 full analysis runs per rolling 24 hours (global), protecting free-tier API quotas.
- **Synthesis ceiling** — each track surfaces at most 3-5 actionables per run; lower-volume themes below the gates are deliberately not surfaced.