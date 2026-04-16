# Catalyst Research AI System

A research-only AI system for catalyst discovery and thesis development. It finds forward-looking catalysts, maps causal chains, highlights direct beneficiaries, and generates structured reports with confirmation/invalidation signals. **No trading, pricing, options-chain, or implied-probability engine.**

## Features

- **Theme-First Catalyst Scanner**: Runs `RSS headlines -> theme clustering -> idea generation` (up to 5 ideas)
- **Evidence-Based Scoring**: Score lines include explicit evidence context (saturation, momentum, domain diversity, milestone clarity)
- **Source Provenance**: Domain transparency, credibility context, and multi-domain confirmation in UI
- **Ticker Selection Quality**: Per-company rationale, direct exposure notes, and peer-relative justification
- **Deep Research Reports**: Structured report with probability/magnitude logic and manual market-check checklist
- **Ideas Watchlist**: Store, filter, archive, bulk-archive, permanently delete, and open deep research quickly
- **RSS Ingestion**: Configurable feeds for news/signal context
- **Research-only**: No buy/sell instructions and no trade execution workflow

## Quick Start (Docker)

From the project root directory:

```bash
cp .env.example .env
# Edit .env and set OPENAI_API_KEY
docker compose up
```

- **API**: http://localhost:8000
- **Dashboard**: http://localhost:8501

## Local Run (No Docker)

From the project root directory (`catalyst researcher - code`):

```bash
# Create and activate virtual environment
python -m venv venv
venv\Scripts\activate   # Windows
# source venv/bin/activate  # Linux/Mac

# Install dependencies and setup
pip install -r requirements.txt
cp .env.example .env
# Edit .env and set OPENAI_API_KEY
```

**Terminal 1** (API) - run from project root:
```bash
uvicorn api.main:app --reload --host 0.0.0.0 --port 8001
```

**Terminal 2** (Dashboard) - run from project root:
```bash
streamlit run dashboard/app.py --server.port 8501
```

All paths are resolved relative to the project root, so make sure you run these commands from:
```
PS C:\Users\ryan\OneDrive\Desktop\personal projects\catalyst researcher\catalyst researcher - code>
```

## Environment Variables

| Variable | Description |
|----------|-------------|
| `OPENAI_API_KEY` | Required. OpenAI API key |
| `MODEL` | LLM model (default: gpt-4o) |
| `BASE_URL` | Optional. OpenAI-compatible API base URL |
| `RSS_FEEDS` | Comma-separated primary RSS feed URLs |
| `RSS_FALLBACK_FEEDS` | Comma-separated fallback RSS feed URLs |
| `API_BASE_URL` | Backend URL for dashboard (local default: http://localhost:8001) |
| `DATABASE_URL` | SQLite path (default: sqlite:///./data/catalyst.db) |

Default RSS feeds (recommended):

- `https://feeds.bbci.co.uk/news/world/rss.xml`
- `https://feeds.bbci.co.uk/news/business/rss.xml`
- `https://www.cnbc.com/id/19854910/device/rss/rss.html`
- `https://www.defensenews.com/arc/outboundfeeds/rss/?outputType=xml`
- `https://www.defense.gov/DesktopModules/ArticleCS/RSS.ashx?ContentType=400&Site=945&max=10`
- `https://gcaptain.com/feed/`

Fallback feed (if primary sources are unavailable):

- `https://www.aljazeera.com/xml/rss/all.xml`

Validate feeds quickly:

```bash
python scripts/validate_rss.py
```

## API Endpoints

| Method | Path | Purpose |
|--------|------|---------|
| POST | `/scan` | Run Catalyst Scanner; returns theme clusters + ranked ideas |
| POST | `/research` | Deep research on ticker + catalyst context |
| POST | `/ideas` | Create idea in DB |
| GET | `/ideas` | List ideas (filter by status, theme; sort by score) |
| GET | `/health` | Health check |

## Success Criteria

- [x] `docker compose up` runs api + dashboard
- [x] Dashboard at localhost:8501
- [x] "Run Scan" returns themes and ranked opportunities
- [x] Score analysis includes evidence context and justifications
- [x] Source provenance is visible per scan card
- [x] Ideas saved and listed with filters/sort/archive/delete
- [x] "Run Research" produces markdown report and saves to idea
- [x] Navigation across Scanner / Watchlist / Deep Research is stable
- [x] Outputs are structured, probability-focused, and research-only
