# Catalyst Researcher — Revamp Spec (v2)

Date: 2026-09-03. Owner: Ryan. This document was the contract for the v2 rebuild. The sections
below are the original draft; a four-lens review (interface, forecasting rigor, operations,
simplicity) changed several decisions before implementation. What was actually built:

**Changed after review**
- Layout: a 48px top bar with three tabs replaces the left rail. Theme follows the system;
  no toggle. Accent color is used only for the primary button and focus rings; probability is
  plain mono text; badges are outlined uppercase mono; status is text.
- Prediction cards are collapsed by default (title, claim, estimate + range, deadline,
  resolution, in-headlines flag) and expand one at a time to the probability ledger, evidence
  columns, resolution rule, signals, and companies.
- Probability ledger is enforced: base rate + adjustment points must equal the estimate within
  3 points (else recomputed and noted), at most 4 adjustments capped at ±25, a range that must
  contain the estimate; confidence is derived from range width.
- Claims are linted for hedge words and filler; deadlines must fall 7 days–12 months out; a
  typed `resolution {type, source, threshold}` replaces the free-text criterion.
- Evidence citations are checked for relevance (token overlap between the point and the
  cited headline); at least 2 supporting and 1 contrary point must survive.
- Signals are typed: dated `by_when` within the window, a named `where_to_check`, and
  `prob_if_observed_pct` that must move the estimate by at least 5 points in the right direction.
- Beneficiaries: 8–10 candidates in one call; ticker must exist on NYSE/Nasdaq, the SEC name
  must match the model's company name (else the server looks the company up by name and
  substitutes), funds/trusts are rejected, at least one `harmed` company is requested. No re-ask.
- Research starts only from a watchlist item (no ad-hoc mode). Report keeps two numbers
  (catalyst probability, company capture) and their product; `thesis_strength` and `peers` are
  gone. Priced-in verdict is checked against a rule-based prior from relative returns since
  the first cited headline, volume ratio, and share of company headlines mentioning the catalyst.
- Watchlist rows store one `snapshot_json` plus the columns the table needs; PATCH accepts only
  status, notes, probability. Manual add, tags, and the legacy `idea` import were cut.
  `GET /watchlist/export` and `POST /watchlist/import` exist as a safety valve.
- Runs are stored server-side (`catalyst_run` table, last 20) so the client keeps nothing but
  in-flight job ids; `GET /catalysts/latest` restores the page.
- Jobs: single process, `asyncio.wait_for` timeout (420s), 2 concurrent, same-kind dedupe
  (`reused: true`), daily cap (`MAX_JOBS_PER_DAY`), no `queued` state.
- LLM client: fallback to `gpt-4o` only on `error.code == model_not_found`; json_object fallback
  only when the API rejects the schema; `finish_reason == length` and refusals raise clear
  errors; request ids and latencies are logged.
- Tickers: SEC snapshot committed under `api/data/`, loaded at import; network refresh in the
  background after startup. Market data has a circuit breaker and a history fallback for quotes.
- Space is `sdk: static` (no Docker). Render serves the same `web/` same-origin.
- Optional `API_TOKEN` header auth; `CORS allow_credentials=False`.
- Cut: count selector, theme toggle, `RSS_FEEDS*` env, themes disclosure, probability bars,
  closes series in research JSON, `/market` router.
- Added after launch (2026-09-03): per-browser watchlists. The SPA generates an anonymous owner
  id, sends it as `X-Owner`, and rows carry `owner_id`. The SPA mirrors its list to localStorage
  and re-imports rows the server has lost, so a free-tier disk reset does not lose a visitor's
  list. `LLM_REASONING_EFFORT` came back with a default of `low` after gpt-5 timings.

---

Original draft follows.

## 0. Why

v1 is a rough draft: a Streamlit UI on top of a FastAPI service that asks an LLM for
"future catalysts" and "stocks that benefit", with a watchlist and a markdown "deep research"
report. Problems reported by the owner:

- UI looks generic ("AI slop"): default Streamlit widgets, jumpy reruns, spinner-only loading.
- "World context" is effectively broken: RSS feeds come only from env vars (unset on Render), so
  the prediction prompt usually runs on *no* headlines and the model free-associates.
- Probabilities, confirmation and invalidation signals are shallow, generic, untestable.
- Stocks are not tied to the claim: no mechanism, no validation that the ticker exists or is
  US-listed, no price data.
- Watchlist is cluttered (25+ columns, sliders, bulk multiselect) and hard to use.
- Deep research is a 13-section markdown dump that asks the user to "manually check" the market.
- Code carries debug instrumentation (`_debug_log`, `debug-874476.log`) and a dead scanner path
  that the live UI never exposes.

## 1. Product shape (v2)

Three screens. Simplicity is the constraint.

1. **Catalysts** — Generate 3–5 forward-looking catalyst predictions grounded in live world
   context (news from the last 72h, clustered into themes). Each prediction is a testable claim
   with a deadline, a decomposed probability, evidence for/against tied to actual headlines,
   and time-bound confirmation/invalidation signals. From a prediction, find **US-listed
   beneficiaries**: validated tickers with the transmission mechanism, exposure type, and a
   delayed price snapshot. Add to watchlist or open research.
2. **Watchlist** — One clean table: ticker, company, catalyst, probability, status, price and
   change, last update. Click a row for a detail drawer (thesis, signals, notes, research).
   Filter by status, search by text. Statuses: `watching`, `confirmed`, `invalidated`,
   `archived`.
3. **Research** — Rebuilt "deep research": evidence-driven, structured report for one
   ticker + catalyst. The backend gathers the evidence (recent news about the company and the
   catalyst via Google News RSS, price history, profile) and the model writes a structured
   assessment: catalyst→P&L link, what has to happen, probability, is-it-priced-in (using the
   actual price move and news volume), key dates, peers, signals, risks, thesis strength.
   Research-only: no buy/sell language (guardrail retained).

Removed: Streamlit dashboard, the theme scanner endpoint (`/scan`), the legacy `ideas` API,
all debug logging.

## 2. Architecture

```
Render (Docker, root Dockerfile)      Hugging Face Space (Docker)          Browser
┌───────────────────────────────┐    ┌───────────────────────────┐    ┌──────────────┐
│ FastAPI  api/                 │◄───┤ static server serving web/│◄───┤ SPA (web/)   │
│  /catalysts /watchlist        │    │ config.js → Render URL    │    │ hash routing │
│  /research /market /jobs      │    └───────────────────────────┘    └──────────────┘
│  serves web/ at /  (same-origin fallback)                          
│ SQLite (or DATABASE_URL Postgres)                                    
│ OpenAI (MODEL env), yfinance, SEC ticker list, RSS/Google News       
└───────────────────────────────┘
```

- **Long operations are jobs.** `POST /catalysts/generate`, `POST /catalysts/beneficiaries`,
  `POST /research` return `{job_id}` immediately. The client polls `GET /jobs/{id}` (every 1.5s)
  and renders real step progress. Jobs live in memory (single instance) with a 2h TTL.
- **No build step** for the frontend: `web/index.html`, `web/styles.css`, `web/app.js`,
  `web/config.js`. Google Fonts allowed (Inter + JetBrains Mono) with system fallbacks.
- **Same code, two deploys.** Render serves API + UI. The Space is a copy of `web/` with a
  `config.js` pointing at Render, served by `space/serve.py` on port 7860.

## 3. Backend modules

```
api/
  main.py                # app, CORS, routers, static mount, lifespan(init_db, warm caches)
  core/config.py         # Settings from env (see §8)
  core/database.py       # engine, init_db(): create tables + one-time import of legacy `idea` rows
  core/jobs.py           # JobStore: create(kind) → Job; run(job, coroutine); progress steps; TTL
  models/watchlist.py    # WatchlistItem (SQLModel table)
  schemas/*.py           # pydantic: catalysts, research, watchlist, market, jobs
  services/llm.py        # chat_json(system, user, schema_model, name) → validated model; retries; mock mode
  services/news.py       # DEFAULT_FEEDS; fetch_world_context(hours=72) → WorldContext; google_news(query, days)
  services/tickers.py    # SEC company_tickers_exchange.json cache; validate(symbols) → US-listed matches
  services/market.py     # yfinance quotes/profile/history with TTL cache; batch
  services/catalysts.py  # generate_predictions(ctx, focus, progress) / find_beneficiaries(pred, progress)
  services/research.py   # run_research(ticker, catalyst, progress) → ResearchReport
  services/guardrails.py # trade-instruction detector (kept, trimmed)
  prompts/catalysts.py, prompts/research.py
  routers/catalysts.py, research.py, watchlist.py, market.py, jobs.py, health.py
tests/                   # pytest; LLM mocked; network calls mocked except in `-m live`
web/                     # SPA
space/                   # HF Space bundle: Dockerfile, README.md (frontmatter), serve.py, (web copy at build)
scripts/build_space.py   # copies web/ → space/web and writes config.js with the Render URL
```

### 3.1 World context (`services/news.py`)

- `DEFAULT_FEEDS`: ~22 feeds built into code (BBC world/business, CNBC top/world/economy, NYT
  business/world, Guardian world, Al Jazeera, MarketWatch top/pulse, Yahoo Finance, Defense News,
  DoD contracts, gCaptain, Fed press, SEC press, FDA press, energy.gov, OilPrice, TechCrunch,
  Ars Technica, Google News Business/World/Technology, Google News `site:reuters.com when:1d`).
  `RSS_FEEDS` env, if set, *adds* to (not replaces) the defaults; `RSS_FEEDS_REPLACE=1` replaces.
- Fetch all feeds concurrently with httpx (timeout 10s each, total budget 20s), parse with
  feedparser from bytes. Never let one bad feed fail the batch.
- Normalize: title, url, source name (feed label or entry.source.title for Google News),
  published (UTC datetime, may be None). Drop entries older than `hours`. Dedupe by normalized
  title (lowercase, strip punctuation, collapse whitespace) and by URL.
- Cluster into themes. Improve on v1: tokens = words ≥3 chars minus stopwords plus bigrams;
  similarity = Jaccard on token sets; greedy assignment with threshold; then merge tiny clusters
  into "Other". **Theme title = the most central headline** (highest summed similarity to
  cluster members), not a bag of capitalized tokens.
- Output `WorldContext {fetched_at, window_hours, headline_count, source_count,
  sources:[{name,count}], themes:[{id, title, headline_count, domains, headlines:[{id, title,
  source, published, url}]}], headlines:[...all, each with stable id "H<n>"]}`.
  Headline ids are what the prompt cites, so sources on predictions are *real URLs*.
- `google_news(query, days=30, limit=15)` → list of headlines (title, source, published, url).
  Google News RSS returns redirect URLs; keep them (they resolve in the browser) and show the
  publisher name from `<source>`.

### 3.2 Ticker validation (`services/tickers.py`)

- Download `https://www.sec.gov/files/company_tickers_exchange.json` with a descriptive
  `User-Agent` (SEC requires it); cache on disk (`data/sec_tickers.json`) and in memory; refresh
  if older than 7 days; if download fails, use the stale cache; if none, validation degrades to
  yfinance-only (`exchange` in {NMS, NGM, NCM, NYQ, ASE, BATS}).
- `US_EXCHANGES = {"Nasdaq", "NYSE", "CBOE"}`; OTC and null excluded.
- `validate(symbols) → dict[symbol, TickerMatch | None]` where
  `TickerMatch {ticker, name, exchange, cik}`. Normalize `BRK.B`→`BRK-B`, strip `$`, uppercase.
- `search(name_fragment, limit)` for the manual add flow.

### 3.3 Market data (`services/market.py`)

- `get_quotes(symbols) → dict[symbol, Quote]` via yfinance `Tickers(...).tickers[s].fast_info`
  in a thread pool; `Quote {symbol, price, previous_close, change_pct, currency, market_cap,
  exchange, year_low, year_high, pct_of_52w_range, as_of, delayed: true, source: "yahoo"}`.
- `get_profile(symbol) → Profile {name, sector, industry, market_cap, avg_volume}` via `.info`
  (slower; only for research and beneficiaries).
- `get_history(symbol, period="6mo") → returns {ret_1w, ret_1m, ret_3m, ret_6m, drawdown_from_high,
  closes: [(date, close)]}` via `yf.download`.
- TTL cache 10 min for quotes, 24h for profile, 1h for history. All failures → None, never raise
  into the request path. Quotes are delayed; the UI labels them "delayed" with the timestamp.

### 3.4 LLM (`services/llm.py`)

- OpenAI-compatible Chat Completions via httpx. `MODEL` env, default `gpt-5`; if the API says
  the model does not exist, retry once with `gpt-4o` and remember the working model for the
  process. For `gpt-5*`/`o*` models omit `temperature`; send `reasoning_effort` only if
  `LLM_REASONING_EFFORT` is set.
- `chat_json(system, user, model_cls, name)`: request `response_format={"type":"json_schema",
  "json_schema":{"name":name,"strict":true,"schema":strict_schema(model_cls)}}`. `strict_schema`
  takes pydantic's JSON schema and makes it OpenAI-strict: `additionalProperties:false`
  everywhere, all properties required, strip `default/title/examples/minimum/maximum/minLength/
  maxLength/pattern/format`. Validate the response with pydantic (this is where numeric bounds
  are enforced, clamping where sensible). If the API rejects the schema (400), retry with
  `{"type":"json_object"}` and the schema pasted into the prompt. Retries: 3 with backoff on
  429/5xx/timeouts. Timeout 180s.
- `LLM_MOCK=1` returns fixtures from `api/services/llm_fixtures.py` keyed by `name`, so the
  whole stack runs locally without a key and tests are deterministic.

### 3.5 Catalyst engine (`services/catalysts.py`)

`generate_predictions(focus: str | None, count: int = 4, progress)` steps:
1. `world_context` — fetch + cluster (progress detail: "412 headlines from 21 sources, 14 themes").
2. `predict` — one LLM call. Prompt gets: today's date; themes with their headlines listed as
   `[H12] (Reuters, 2h ago) Title`; the optional user focus; strict methodology.
3. `validate` — drop predictions whose `resolution_deadline` is in the past or whose
   `evidence.supporting` cites no valid headline id; clamp probabilities; resolve headline ids
   to `sources`; compute `novelty` = share of cited headlines that mention the claim directly
   (LLM-reported `already_in_headlines` flag, kept as a label).

`CatalystPrediction` schema (what the model returns, minus resolved fields):
```
id (server), title, claim (one sentence, the thing that will or will not happen),
resolution_criterion (how we will know; observable), resolution_deadline (YYYY-MM-DD),
horizon_label ("by Q1 2027"), thesis (2–4 sentences: the causal chain from world state to claim),
probability: {
  estimate_pct (1–99), base_rate_pct, base_rate_rationale,
  adjustments: [{factor, direction: "up"|"down", points, rationale}],   # sum ≈ estimate − base
  confidence: "low"|"medium"|"high", key_uncertainties: [str]
},
evidence: { supporting: [{point, headline_ids:[str]}], contrary: [{point, headline_ids:[str]}] },
already_in_headlines: bool, novelty_note,
signals: {
  confirmation: [{signal, where_to_check, by_when}],   # 3–5, observable, dated
  invalidation: [{signal, where_to_check, by_when}]
},
affected_industries: [{industry, effect: "benefit"|"harm", mechanism}],
tags: [str]
sources (server-resolved): [{id, title, source, url, published}]
```

`find_beneficiaries(prediction, progress)` steps:
1. `candidates` — LLM call: 6–8 companies, each `{ticker, company_name, direction:
   "benefits"|"harmed", exposure_type: "pure_play"|"major_segment"|"diversified",
   mechanism (catalyst → revenue/margin/multiple, with the segment named), why_over_peers,
   linkage_confidence: "direct"|"indirect", time_to_impact}`. Prompt says: US-listed common
   stock or ADR on NYSE/Nasdaq only; no OTC; use the primary listing ticker.
2. `validate_tickers` — SEC + yfinance. Drop unknown/OTC. If fewer than 4 remain, one more
   LLM call asking for replacements excluding rejected symbols. Record `rejected:[{ticker,
   reason}]` in the result so the UI can say "2 suggestions dropped: not US-listed".
3. `quotes` — attach `Quote` (+ sector/industry) to each.
Result: `Beneficiaries {prediction_id, companies:[...], rejected:[...], as_of}`.

### 3.6 Research (`services/research.py`)

`run_research(ticker, catalyst_title, catalyst_thesis, watchlist_id | None, progress)`:
1. `validate` — SEC/yfinance match; 404-style error if not US-listed.
2. `market` — quote, profile, 6mo history → `MarketSnapshot`.
3. `evidence` — Google News: `"{company}" {top catalyst keywords}` (30d, 12), `"{company}"`
   (14d, 10), `{catalyst keywords}` (14d, 10). Dedupe. Evidence ids `E<n>`.
4. `analyze` — one LLM call with snapshot + evidence → `ResearchReport`:
```
summary (≤3 sentences), catalyst_link {segment, mechanism, materiality: "low"|"medium"|"high", rationale},
what_must_happen: [{step, status: "done"|"pending"|"unknown", evidence_ids}],
probability {estimate_pct, rationale, confidence},
priced_in {verdict: "low"|"partial"|"high", rationale (must reference the price move numbers), evidence_ids},
key_dates: [{date, event, why_it_matters}],
peers: [{ticker, name, sensitivity: "higher"|"similar"|"lower", note}],
signals {confirmation:[{signal, where_to_check, by_when}], invalidation:[...]},
risks: [{risk, severity: "low"|"medium"|"high", mitigant}],
thesis_strength {score_1_10, rationale},
evidence_used: [ids]
```
   Server resolves ids to `sources`, validates peer tickers (drop non-US), runs the guardrail
   on all free text, stores `research_json` + `research_at` on the watchlist item if given.

### 3.7 Watchlist (`models/watchlist.py`)

```
WatchlistItem:
  id, created_at, updated_at, status ('watching'|'confirmed'|'invalidated'|'archived'),
  ticker, company_name, exchange,
  catalyst_title, catalyst_claim, catalyst_thesis, resolution_deadline, probability_pct,
  mechanism, exposure_type, direction,
  confirmation_signals (JSON text), invalidation_signals (JSON text), sources (JSON text),
  tags (JSON text), notes (text),
  price_at_add, research_json (JSON text), research_at,
  origin ('catalyst'|'manual'|'legacy')
```
Endpoints: `GET /watchlist?status=&q=` (sorted updated_at desc, archived hidden unless asked),
`POST /watchlist`, `GET /watchlist/{id}`, `PATCH /watchlist/{id}` (status, notes, tags,
probability_pct, signals), `DELETE /watchlist/{id}` (permanent), `GET /watchlist/quotes`
(quotes for all active tickers in one call). Legacy `idea` rows are imported once on startup
(`origin='legacy'`), the old table left in place.

### 3.8 Jobs (`core/jobs.py`)

`Job {id, kind, status: queued|running|done|error, steps:[{key, label, status, detail, seconds}],
result, error, created_at, updated_at}`. `progress(key, label, detail=None)` marks the previous
step done and starts a new one. Errors capture a user-readable message plus the failing step.
`GET /jobs/{id}`; 404 after TTL or after a process restart (client shows "The API restarted;
run it again").

### 3.9 Health

`GET /health → {status, version, model, llm_configured, db, sec_tickers_loaded, uptime_s}`.
`version` = git short SHA baked at build (`APP_VERSION` env / `VERSION` file) so deploys are
verifiable from outside.

## 4. Prompt principles

- Analyst persona with explicit methodology: reference class → base rate → adjustments; claims
  must be falsifiable with a deadline; cite headline ids; separate what is known from what is
  inferred; say what would change the estimate.
- Ban filler ("remains to be seen", "global uncertainty"). Ban trade instructions.
- Signals must be observable events with a place to check (a scheduled release, a filing, a
  vote, a data print, a company disclosure) and a date or window.
- Companies must be named with the segment that is exposed and how the effect reaches the
  P&L; state exposure type honestly (a diversified mega-cap is `diversified`, not a pure play).
- Predictions should be *not yet consensus* when possible, but the model must flag when the
  claim is already in the headlines.

## 5. Frontend design

Direction: a quiet, dense, editorial research terminal. Not a landing page.

- **Tokens** (dark default, light via `prefers-color-scheme` and a toggle):
  bg `#0b0c0f`, surface `#12141a`, surface-2 `#181b22`, border `#242832`, text `#e7e9ee`,
  muted `#8d93a1`, accent `#e5b451` (amber; used for primary action and probability),
  up `#3fcf8e`, down `#f26d63`, info `#6ea8fe`. Light: bg `#f6f6f4`, surface `#ffffff`,
  border `#e3e3df`, text `#15171c`, muted `#666c78`, accent `#a26b00`.
- **Type**: Inter (UI) 14px base / 1.5, JetBrains Mono for numbers, tickers, dates. Headings
  are weight 600, no oversized hero text. Tabular numerals.
- **Layout**: 220px left nav (Catalysts / Watchlist / Research + API status dot + theme
  toggle), content max-width 1180px, 24px gutters. Tables with 1px row dividers, no zebra.
- **Motion**: only opacity/transform, 140ms ease-out, `prefers-reduced-motion` respected. No
  bouncing, no gradients, no glow, no skeleton shimmer loops. Loading = a **step list** with
  live check marks and elapsed time, driven by the job endpoint, plus a short honest note
  ("Model calls take 20–60s").
- **API waking**: on load, `GET /health`; if it fails, show "Waking the API (free tier sleeps;
  up to ~60s)" with a retry countdown, not a broken page.
- **Catalysts page**: header row (Generate button, optional focus input "e.g. energy, Asia,
  rates", count select 3–5). World context strip after a run: "412 headlines · 21 sources ·
  fetched 14:02 UTC" with a "Themes" disclosure listing theme titles and counts.
  Prediction card: title; claim in a quote-like block; probability as a number with a thin bar
  and confidence label; horizon; thesis; two-column "Why it could happen / What argues
  against" with headline chips (source + time, link); signals table (Confirmation /
  Invalidation with where-to-check and by-when); "Find US-listed companies" button →
  beneficiaries table (ticker mono, company, exposure badge, direction, price + change colored,
  market cap, mechanism; row actions: Watch, Research). Dropped tickers are noted in one line.
- **Watchlist page**: status filter chips (Watching / Confirmed / Invalidated / Archived /
  All), search input. Table columns: Ticker · Company · Catalyst · Prob · Status · Price ·
  Δ day · Updated · actions (Research, Archive, Delete). Row click opens a right drawer
  (420px): claim, thesis, mechanism, deadline, signals as checklists, notes textarea (autosave
  on blur), status select, sources, research summary (link to Research). Manual add: small
  form (ticker with SEC lookup, catalyst title, one-line thesis).
- **Research page**: picker (watchlist item or ad-hoc ticker + catalyst), Run → step list →
  report: header with snapshot strip (price, day Δ, 1m/3m returns, 52w position, market cap,
  sector); sections in the order of §3.6; signals as a two-column table; sources list.
  "Research-only" footer line, small.
- **Empty states** are one sentence and one action. Errors are inline, specific, and keep
  the previous content on screen.
- **State**: last catalysts result and last research kept in `localStorage` so a reload does
  not lose them; watchlist is server truth.

## 6. Deploy

- Root `Dockerfile` (Render): copies `api/`, `web/`, `VERSION`; runs uvicorn on `$PORT`
  (default 8000). `requirements.txt` gains `yfinance`, `pandas` (yfinance dep), drops
  `streamlit`, `python-dateutil` stays; adds `psycopg[binary]` so `DATABASE_URL=postgresql://`
  works if Ryan adds a free Postgres (Render's SQLite is on ephemeral disk unless a disk is
  attached; the watchlist resets on every deploy otherwise).
- `space/`: `Dockerfile` (python:3.12-slim, `serve.py`, port 7860), `README.md` frontmatter
  (`sdk: docker`, `app_port: 7860`), `web/` copied by `scripts/build_space.py` with
  `config.js` = Render URL. Deploy via `HfApi.upload_folder`.
- `docker-compose.yml`: one service (api) for local runs; `.env.example` updated.

## 7. Testing

- `pytest` with `LLM_MOCK=1`; network mocked with recorded fixtures for SEC/yfinance/RSS.
- Tests: news normalization/dedupe/clustering; ticker normalization + US filter; strict
  schema conversion; prediction validation (past deadline dropped, bad headline ids dropped);
  beneficiaries drop OTC and re-ask; watchlist CRUD + legacy import; jobs progress; research
  assembly; guardrail.
- Browser check: run API locally with `LLM_MOCK=1`, drive the SPA in the in-app browser,
  screenshot each page in dark and light, mobile width sanity.
- Live check after deploy: `/health` version matches the pushed SHA; one real generate run;
  one beneficiaries run; one research run; Space loads and talks to Render.

## 8. Config (env)

| Var | Default | Notes |
|---|---|---|
| `OPENAI_API_KEY` | — | required for real runs |
| `MODEL` | `gpt-5` | falls back to `gpt-4o` if unknown |
| `BASE_URL` | `https://api.openai.com/v1` | OpenAI-compatible |
| `LLM_REASONING_EFFORT` | unset | sent only for gpt-5*/o* models |
| `LLM_MOCK` | `0` | `1` = fixtures, no network to OpenAI |
| `DATABASE_URL` | `sqlite:///./data/catalyst.db` | Postgres supported |
| `RSS_FEEDS` | unset | extra feeds, comma-separated |
| `RSS_FEEDS_REPLACE` | `0` | `1` = use only `RSS_FEEDS` |
| `SEC_USER_AGENT` | `catalyst-researcher (contact: ryan@barzion.net)` | SEC requires a contact UA |
| `CORS_ORIGINS` | `*` | |
| `APP_VERSION` | from `VERSION` file | set at build |
