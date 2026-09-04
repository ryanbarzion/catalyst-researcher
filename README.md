# Catalyst Researcher

Forward-looking catalyst research for one person's notebook. It reads the last 72 hours of news,
asks a model for a handful of testable claims about the next 2–12 months, checks the model's
work (arithmetic, citations, dates, wording), finds US-listed companies tied to each claim with
verified tickers and delayed quotes, keeps a watchlist, and writes an evidence-driven research
note per company. Research only: no buy/sell language anywhere.

## Screens

- **Catalysts** — Generate four predictions. Each is a definite claim with a resolution rule and
  deadline, a probability ledger (reference class → base rate → adjustments → estimate with a
  range), evidence for and against cited to real headlines, and dated confirmation/invalidation
  signals with the probability you would assign if each is observed. From a prediction, find
  companies: the model proposes 8–10, the server keeps only NYSE/Nasdaq operating companies whose
  ticker matches the company name, then attaches quotes.
- **Watchlist** — One table: ticker, company, catalyst, deadline, probability, status, price,
  day change. Click a row for the claim, thesis, mechanism, signals, notes, and a link to the
  research note. Status is `watching`, `confirmed`, `invalidated`, or `archived`. Export/import
  as JSON. Each browser gets its own list: the app generates an anonymous id, sends it as
  `X-Owner`, and rows are scoped to it. The browser also keeps a copy of its list and puts it
  back automatically if the server's database was reset (free hosting has no durable disk).
- **Research** — For a watchlist item: quote, six-month returns relative to SPY, return since the
  first cited headline, volume ratio, and recent news volume are gathered first; the model then
  writes the note (link to earnings, what must happen, probability the company captures the
  effect, whether it is priced in versus a data-driven prior, key dates, signals, risks). Every
  claim in the note cites evidence ids that resolve to real articles.

## Architecture

```
web/            static single-page app (index.html, styles.css, app.js, config.js); no build step
api/
  main.py       FastAPI app; serves web/ at /; optional X-API-Token auth
  core/         config (env), database (SQLModel), jobs (background jobs with step progress)
  services/     news (26 feeds + Google News), tickers (SEC directory), market (yfinance),
                llm (OpenAI structured output + mock), catalysts (engine), research (engine),
                quality (lint), guardrails, calendar
  routers/      /catalysts /watchlist /research /jobs /health
  prompts/      the two prompt files
tests/          pytest; unit tests need no network, `-m live` tests do
space/          Hugging Face Space (static) bundle; scripts/build_space.py assembles and uploads it
```

Long operations are jobs: `POST /catalysts/generate`, `POST /catalysts/runs/{run}/predictions/{id}/beneficiaries`,
and `POST /research/{watchlist_id}` return a `job_id`; the UI polls `GET /jobs/{id}` and shows
real step progress. Runs are stored server-side (`GET /catalysts/latest`), so a reload never
loses results.

## Run locally

```bash
py -3.14 -m pip install -r requirements.txt
```

Create `.env` (see `.env.example`). With `LLM_MOCK=1` the whole app runs without an OpenAI key,
using canned model output but real news, tickers, and quotes.

```bash
py -3.14 -m uvicorn api.main:app --port 8000 --reload
```

Open http://localhost:8000. Tests:

```bash
py -3.14 -m pytest tests -m "not live" -q
```

## Deploy

- **API + UI on Render**: builds from the root `Dockerfile`. Set `OPENAI_API_KEY`, `MODEL`
  (default `gpt-5`; falls back to `gpt-4o` only if the key cannot use the configured model),
  and `DATABASE_URL`. Render's disk is ephemeral: with the SQLite default the server-side rows
  reset on every deploy and `/health` reports `db.persistent: false`; the browser mirror restores
  each visitor's own list on their next visit. Point `DATABASE_URL` at a Postgres (Neon or
  Supabase) for server-side durability across devices. Optional: `API_TOKEN` to require a token on API calls,
  `MAX_JOBS_PER_DAY` (default 120) as a spend guard.
- **Space on Hugging Face**: a static copy of `web/` pointed at the Render API.

```bash
py -3.14 scripts/build_space.py --upload
```

## Configuration

| Variable | Default | Notes |
|---|---|---|
| `OPENAI_API_KEY` | — | required unless `LLM_MOCK=1` |
| `MODEL` | `gpt-5` | any OpenAI chat model with structured outputs |
| `FALLBACK_MODEL` | `gpt-4o` | used only on `model_not_found` |
| `LLM_REASONING_EFFORT` | `low` | sent for gpt-5 / o-series models; `medium` is noticeably slower |
| `LLM_TIMEOUT_S` | `300` | per model call |
| `BASE_URL` | `https://api.openai.com/v1` | OpenAI-compatible endpoint |
| `LLM_MOCK` | `0` | `1` = fixtures instead of the model |
| `DATABASE_URL` | `sqlite:///./data/catalyst.db` | Postgres URLs work as-is |
| `SEC_USER_AGENT` | contact string | SEC requires a contact in the User-Agent |
| `API_TOKEN` | unset | when set, API calls need `X-API-Token` |
| `MAX_JOBS_PER_DAY` | `120` | model runs per day, across all users |
| `CORS_ORIGINS` | `*` | comma-separated |
| `APP_VERSION` | `VERSION` file | shown in `/health` and the top bar |

## Data sources

- News: BBC, CNBC, NYT, Guardian, Al Jazeera, MarketWatch, Yahoo Finance, Defense News, DoD,
  gCaptain, Fed, SEC, FDA, energy.gov, OilPrice, TechCrunch, Ars Technica, Google News sections
  and a Reuters search feed. Feed list lives in `api/services/news.py`.
- Tickers: SEC `company_tickers_exchange.json` (snapshot committed, refreshed weekly).
- Quotes and history: Yahoo Finance via `yfinance`. Delayed. Labeled as such in the UI.
- Research evidence: Google News RSS searches for the company and the catalyst.
