# CLAUDE.md — Global Supply Chain Index

## Project Overview

Real-time supply chain health dashboard built with Python/Dash. Scores 8 global categories from published data into a weighted composite index (0–100), plus two separate sector indexes (Semis and Aero, 7 sector categories) that never mix with the composite, and serves both interactive visualizations and a public JSON API. Methodology version 2 (`config.METHODOLOGY_VERSION`); the designs are `docs/superpowers/specs/2026-10-22-score-rebuild-design.md` and, for the sector indexes, `docs/superpowers/specs/2026-10-23-sector-indexes-design.md`, but where they and the code disagree, the code (and this file) win.

## Tech Stack

- **Framework:** Dash 4.4 (wraps Flask), Dash Bootstrap Components (versions pinned in `requirements.txt`)
- **Visualizations:** Plotly; Pillow draws the `/og.png` share card
- **Data:** Pandas, NumPy, openpyxl (reads the TPU workbook)
- **Production server:** Gunicorn (1 worker, 4 gthreads, 120s timeout)
- **Databases:** PostgreSQL (prod via Neon) / SQLite (dev fallback). Subscribers, daily score history, latest dashboard snapshot, newsletter send log, disruption register, river gauge readings, last good PortWatch data
- **Data sources (all free):** FRED, NY Fed GSCPI CSV, IMF PortWatch (ArcGIS), U.S. Treasury Fiscal Data (DTS), Caldara-Iacoviello GPR (.dta) and TPU (.xlsx) files, USDA AgTransport Socrata (STB rail), GDACS, USGS water services, PEGELONLINE (Kaub, stored only), Open-Meteo (map weather), yfinance, Bank of Japan Time-Series Data Search API (Semis; no key, terms below)
- **AI:** Anthropic API (Claude, default model `claude-sonnet-5-5`). Display only: no category score depends on it
- **Sentiment:** none. VADER and `vaderSentiment` were removed in methodology v2
- **Caching:** File-based with atomic writes, 1-hour default TTL
- **Rate limiting:** Flask-Limiter on `/api/v1/*` only: 500/hour and 2000/day per visitor IP
- **Python:** 3.13.1 (`.python-version`)
- **Deployment:** Render

## Running the App

```bash
DATABASE_URL= GSC_DISABLE_BACKGROUND=1 venv/bin/gunicorn app:server -c gunicorn.conf.py   # Local preview (SQLite, no fetch loop)
python app.py                                    # Dev: http://127.0.0.1:8050 (writes whatever DATABASE_URL points at)
gunicorn app:server -c gunicorn.conf.py          # Prod
DATABASE_URL= GSC_DISABLE_BACKGROUND=1 venv/bin/python -m pytest tests/   # Tests (pytest is not in requirements.txt)
RUN_LIVE_CLAUDE=1 python -m pytest tests/test_claude_integration.py   # Paid: real Claude calls
DATABASE_URL= GSC_DISABLE_BACKGROUND=1 venv/bin/python scripts/compute_anchors.py   # Regenerates data/score_anchors.json (methodology change; see below)
```

`GSC_DISABLE_BACKGROUND=1` stops the background updater when the app is imported (tests, local previews). Plain `python` may not be on PATH; use `venv/bin/python`.

## Environment Variables

```bash
FRED_API_KEY              # Recommended. Without it FRED series come from the public CSV download
DATABASE_URL              # PostgreSQL (omit for SQLite fallback)
ADMIN_TOKEN               # Bearer token for /api/v1/newsletter-data and /api/v1/admin/*
ANTHROPIC_API_KEY         # Optional. Headline severity, briefing, report, port summaries, disruption register
ANTHROPIC_MODEL           # Default claude-sonnet-5-5
ANTHROPIC_EFFORT          # Default medium
AI_WEB_SEARCH             # Set to 0 to turn off Claude web search
AI_CACHE_TTL_SECONDS      # Default 86400 (daily Claude runs: briefing, report, ports, register, web search)
AI_FAILURE_RETRY_SECONDS  # Default 3600
NEWS_AI_REFRESH_SECONDS   # Default 21600 (incremental headline scoring every 6 h)
NEWS_RSS_REFRESH_SECONDS  # Default 3600 (between Claude runs, new RSS headlines join the alerts unscored)
NEWSLETTER_SECRET         # Signs unsubscribe links (falls back to ADMIN_TOKEN)
NEWSLETTER_POSTAL_ADDRESS # Footer address for the newsletter (CAN-SPAM)
SMTP_SERVER, SMTP_PORT, SMTP_USERNAME, SMTP_PASSWORD, RECIPIENT_EMAIL, WEBSITE_URL  # Newsletter cron
RUN_LIVE_CLAUDE           # Set to 1 to run the paid Claude integration tests
CF_ANALYTICS_TOKEN        # Cloudflare Web Analytics site token (public; default in config.py). "" turns analytics off
PORT                      # Server port (default 10000)
```

`config.HISTORY_*` (not `HISTORY_DAYS`, the dashboard's 90-day window) configure the history page: `HISTORY_START_DATE` (2019-01-11, the first day with all eight categories), `HISTORY_BACKFILL_END_DATE` and `HISTORY_BACKFILL_MONTH` (what the page says about the backfill), `HISTORY_LIVE_FROM_DATE` (the chart's rule where live recording starts), `HISTORY_CHANGE_DAYS`, `HISTORY_CACHE_KEY`, `HISTORY_CACHE_MAX_AGE_SECONDS`, `HISTORY_SIGNUP_RATE_LIMIT`, the page title and description, and `HISTORY_EPISODES` (six research episodes with sourced text; the wording is Will's to approve). `SITEMAP_PATHS` has four paths (`/`, `/docs`, `/report`, `/history`). `/history` has its own share title and description in `api/share.py`.

Daily email constants in `config.py` (not environment variables): `NEWSLETTER_FRESH_HOURS` (30), `NEWSLETTER_FALLBACK_HOURS` (72), `NEWSLETTER_MIN_ARTICLES` (8), `NEWSLETTER_MAX_ARTICLES` (24), `NEWSLETTER_MEMORY_DAYS` (7).

Other tunables read from the environment in `config.py`: `NEWS_WEB_SEARCH_MAX_USES` (8), `PORT_WEB_SEARCH_MAX_USES` (25), `REGISTER_WEB_SEARCH_MAX_USES` (8), `FRED_SCORE_LOOKBACK_DAYS` (730; used only by the old percentile helpers in `fred_client.py`, which no provider calls).

## Project Structure

```
app.py                    # Entry point, startup layers, background thread, Dash callbacks, /health, security headers
config.py                 # ALL tunable constants: weights, freshness, lags, input weights, radii, tiers, colors, AI settings
gunicorn.conf.py          # 1 worker, 4 threads, gthread
assets/terminal.css       # Terminal stylesheet: tokens, grid, panes, tablet and phone rules
assets/terminal.js        # Tap-to-focus tooltips, Escape closes Subscribe, map drag/zoom off on touch
data/
  score_anchors.json      # Frozen anchors (generated by scripts/compute_anchors.py; loaded as config.SCORE_ANCHORS)
  aggregator.py           # Runs providers (_FETCH_TASKS 3 workers, _SECTOR_TASKS 2), fallbacks/exclusions, stored composite, sector blocks
  cache.py                # Atomic file-based TTL cache
  long_history.py         # Long index history for /history: one database read per UTC day, memory copy plus disk copy (index_history_long_v1)
  database.py             # PostgreSQL/SQLite lazy-resolved abstraction
  status.py               # Loading status messaging
  runtime.py              # RefreshTasks executor, @serialized, memory usage
  llm.py                  # Shared Anthropic client used by every AI call
  ai_analyst.py           # Claude headline scoring, briefing, full report, newsletter briefing
  news_alerts.py          # Headlines (display only): incremental Claude scoring, topic tags, briefing/report runs
  web_news.py             # Daily Claude web search for news (merged ahead of RSS)
  register.py             # Claude disruption register (shadow mode, stored as geo_register)
  port_analyst.py         # Claude per-port summaries + disruption penalties (map only)
  portwatch.py            # IMF PortWatch chokepoint transits: corridor ratios, chokepoint_score, traffic pane
  gscpi_client.py         # NY Fed GSCPI CSV loader (6h cache; a failed download reuses a copy up to 60 days old, an unreadable file raises)
  rss_fetcher.py          # Shared 5-minute RSS snapshot (4 feeds at a time)
  news_sources.py         # 17 RSS feeds
  news_selection.py       # Low-signal filtering, dedupe, newsletter article selection
  ports_data.py           # 37 major ports (name, lat, lon, keywords; word-boundary matching)
  unsubscribe.py          # HMAC-signed unsubscribe tokens
  sources/
    markets.py            # Guarded Yahoo helpers: last_quote, close_on, scale_live
    treasury.py           # DTS customs deposits and the tariff burden series
    tpu.py                # Caldara et al. TPU workbook (daily + monthly)
    gpr.py                # Caldara-Iacoviello GPR files (daily + monthly)
    rail.py               # STB EP 724 weekly carloads via USDA AgTransport
    fed_surveys.py        # Philadelphia, Empire, Dallas prices paid (FRED); delivery times (context)
    gdacs.py              # GDACS Orange/Red events, hazard_score
    waterways.py          # Mississippi at St. Louis (USGS), Kaub (stored only)
    boj.py                # Bank of Japan API: CGPI series parser (raises on empty/reshaped replies), 24 h cache, 6 h failure cache
  providers/
    base.py               # Abstract BaseProvider interface
    readings.py           # InputReading, period_end, freshness_status, blend_inputs, inputs_metadata, monthly_daily, yoy_percent
    prices.py             # Shared price cleaning and CPI deflation helpers
    supply_chain.py       # GSCPI, anchored. BDRY and WEI are hover context only
    chokepoints.py        # PortWatch transits through 8 corridors
    energy.py             # Brent, ULSD, TTF: anchored log real prices, live Yahoo scaling, spike penalty
    tariffs.py            # Tariff burden (DTS / BOPGIMP) + daily TPU. EPUTRADE is hover context only
    geopolitical.py       # Daily GPR, anchored; register hook at GEO_REGISTER_WEIGHT (0)
    freight.py            # TSIFRGHT YoY + weekly STB rail YoY, anchored
    inputs.py             # Fed prices-paid composite + real copper and aluminum
    physical.py           # GDACS hazards near ports + Mississippi
    weather.py            # Open-Meteo, all 37 ports: MAP ONLY, not a composite category
    fred_client.py        # Shared FRED wrapper (public CSV when no key), fetch_fred_full for anchors
    semis.py              # Semis sector: BOJ memory and logic import prices (YoY), Fed G.17 fab utilization; BOJ_CATEGORIES
    aero.py               # Aero sector: G.17 throughput, M3 delivery flow, PPI mill prices, PPI forgings and castings
  fallback_snapshot_safe.json  # Committed cold-start fallback (only cache file in git)
components/
  layout.py               # Terminal grid assembly and the API modal
  terminal.py             # Pane builders: header, readout, quotes, chokepoints, headlines, briefing, category table
  terminal_data.py        # Pure math: TIER_COLORS, tier_for, category_rows, index_summary, index_history
  workspace.py            # Snapshot helpers: safe text and links, news selection, tab-scoped CSV export (credit column: PortWatch on chokepoints and physical, BOJ credit and terms on BOJ rows)
  workspace_callbacks.py  # Tab switch, in-place refresh, news filters, trend range, CSV
  history_data.py         # Pure history math: daily index from eight stored category rows, episodes, /history.csv text
  history_chart.py        # History chart markup (inline SVG) and CHART_CSS
  charts.py               # World map
  feed.py                 # Relative-time formatting for headline ages
  skeleton.py             # Loading skeleton grid
scoring/
  anchors.py              # transform_value, anchored_score, score_raw, get_anchor
  engine.py               # Weighted composite, renormalized_weights, snapshot_composite, tiers
api/
  routes.py               # /api/v1/latest (public), /api/v1/newsletter-data (admin), limiter setup
  admin.py                # /api/v1/admin/subscribers, verify_admin()
  newsletter.py           # /unsubscribe (GET confirm page, POST unsubscribe)
  briefing.py             # On-demand AI briefing helper (no button in the Terminal UI)
  report.py               # /report page (Terminal look)
  docs.py                 # /docs methodology page (Terminal look; numbers read from config at request time)
  share.py                # /robots.txt, /sitemap.xml, /og.png share card (Pillow), Open Graph tags + Cloudflare beacon on /, /docs, /report, /history
  history.py              # /history page (Terminal look), /history.csv, POST /history/signup (rate limited)
scripts/
  compute_anchors.py      # Downloads full histories, writes data/score_anchors.json (offline, no DB); --sectors-only merges sector anchors only
  rebuild_category_history.py  # Recomputes stored daily category scores (8 global + 7 sector categories) from source data (dry run by default); the sector backfill uses --sectors-only
  backtest_composite.py   # Prints the global composite and both sector indexes at past episodes (SQLite only)
  send_newsletter.py      # Cron job for email delivery
  refresh_fallback_snapshot.py  # Rewrites data/fallback_snapshot_safe.json from DB/disk
```

---

## Architecture

### Data Flow

```
Background daemon thread (every 5 min)
  → _FETCH_TASKS (3 workers) runs the 8 global providers + news + market + port summaries
    + chokepoint traffic + disruption register
  → _SECTOR_TASKS (2 workers) runs the 7 sector providers, so a hung sector job never holds
    a worker a global job needs. Global provider futures are collected first, on the global
    deadlines alone; sector futures are collected last, after news and port summaries
  → each provider has its own deadline (45 s; 150 s for freight and physical;
    SECTOR_PROVIDER_TIMEOUT_SECONDS 60 for sector providers, SECTOR_PROVIDER_TIMEOUT_OVERRIDES
    aero_forge_cast 120, aero_mill_prices 90)
  → failed/timed-out category: last stored score while younger than CATEGORY_DROP_AFTER_DAYS
    (flagged fallback + stale), otherwise excluded; InputsExpired (every input past its drop
    window) is excluded at once, no stored score
  → composite over present weighted categories, weights renormalized explicitly
  → sector indexes (result["sectors"]) from each sector's own categories only
  → Writes to _DATA_CACHE (memory, protected by _LOCK) + disk (atomic)
  → Writes daily scores and the dashboard snapshot to the database (each at most hourly)

Main thread (serves requests)
  → Reads _DATA_CACHE under _LOCK — NEVER blocks on API calls
  → Dash callbacks render from cached snapshot
  → serve_layout() called on every page load (re-reads the disk cache if memory is stale or older)
```

### Fallback Chain (cold-start resilience)

1. In-memory `_DATA_CACHE` (current session)
2. Disk cache via `get_cached_dashboard()` (< 24h TTL)
3. Database snapshot via `load_dashboard_snapshot()` (`dashboard_snapshot` table, saved at most hourly and only when no weighted category is excluded or on a fallback)
4. `data/fallback_snapshot_safe.json` (committed), only if younger than `FALLBACK_SNAPSHOT_MAX_AGE_DAYS` (14). Alerts, briefing, report, and disruptions are cleared on load
5. `build_skeleton_layout()` (polls every 1s and reloads the page once data is ready)

Startup data older than 2 hours is marked provisional (`_DATA_IS_FRESH = False`). A stored snapshot counts as current when every weighted category is in `current_scores` or `excluded_categories` (`_has_current_categories`); sector keys are not required. `_migrate_keys` strips `config.RETIRED_CATEGORIES` (and disruptions naming them) from an old snapshot and recomputes `degraded`.

### Threading Model

```python
_DATA_CACHE = None           # Latest snapshot
_LAST_UPDATE = None          # UTC datetime
_DATA_IS_FRESH = False       # True after first successful fetch
_LAST_FETCH_STATUS = "starting"  # starting|running|ok|failed
_LAST_FETCH_ERROR = None     # Exception class name only (public on /health)
_LAST_FETCH_DURATION_SECONDS = None
_FETCH_STARTED_AT = None     # Start of the fetch in progress
_HAS_FETCHED_OK = False      # Any successful fetch since boot
_LOCK = threading.Lock()     # Protects ALL globals above
```

All global state reads/writes MUST use `with _LOCK:`. The background thread runs as a daemon and sleeps 300s between fetches (60s on error).

### Auto-Refresh

- Panels update in place (no page reload) via `refresh-interval` in `components/workspace_callbacks.py`, which keeps filters and scroll position
- **Provisional** (stale startup data): every 20s
- **Fresh data**: every 5 min
- There is no Refresh button; the interval callbacks re-read the cache and never call providers
- Only the skeleton screen does a full `window.location.reload()` (clientside callback) once data is ready

---

## Scoring System

### Weights (config.py — must sum to exactly 1.0)

```python
CATEGORY_WEIGHTS = {
    "supply_chain":  0.20,  # NY Fed GSCPI, anchored
    "chokepoints":   0.15,  # IMF PortWatch transits through eight corridors
    "energy":        0.15,  # Brent, NY Harbor ULSD, TTF: real prices plus spike penalty
    "tariffs":       0.15,  # tariff burden + trade policy uncertainty
    "geopolitical":  0.10,  # Caldara-Iacoviello daily GPR (register in shadow)
    "freight":       0.10,  # TSIFRGHT YoY + weekly STB rail YoY
    "inputs":        0.10,  # Fed prices paid + real copper and aluminum
    "physical":      0.05,  # GDACS hazards near ports + Mississippi
}
```

`weather` is NOT a weighted category (map only). Old `weather` rows in the DB are left alone.

The engine validates `sum(weights) ≈ 1.0` (atol=0.01) and raises `ValueError` if not. It does NOT auto-normalize. When a category is excluded, the aggregator calls `scoring.engine.renormalized_weights(CATEGORY_WEIGHTS, present)` explicitly and passes the result in. The weights shown in the category table, CSV and `/api/v1/latest` stay nominal, so under an exclusion they do not sum to the composite; `/docs` says so.

### Sector indexes (config.SECTORS)

Two indexes, each built ONLY from its own categories (like S&P Global's sector PMIs). Global is never blended into a sector and no sector into Global (GSCPI already contains the Taiwan and Korea PMIs).

```python
SECTORS = {
    "semiconductor": {"label": "Semis", "title": "Semiconductor", "min_categories": 2,
                      "weights": {"semis_memory_prices": 1/3, "semis_logic_prices": 1/3, "semis_fab_utilization": 1/3}},
    "aerospace":     {"label": "Aero", "title": "Aerospace", "min_categories": 3,
                      "weights": {"aero_throughput": 1/4, "aero_flow": 1/4, "aero_mill_prices": 1/4, "aero_forge_cast": 1/4}},
}
TABS = ("global", *SECTORS)   # header tab order; "global" = CATEGORY_WEIGHTS composite
DEFAULT_TAB = "global"        # any unknown tab key (e.g. an old "baseline" session value) shows Global
```

- Index = sector weights renormalized over the categories with a score (measured, stale or stored fallback), i.e. the equal-weight mean; None below `min_categories` (Semis 2 of 3, Aero 3 of 4). Past days follow the same coverage rule.
- `config.py` raises at import if any sector's weights do not sum to 1.0.
- Sector categories never appear in the composite, the global `disruptions`, the global `degraded` / `fallback_categories` / `stale_categories` / `excluded_categories`, the top-level `categories` of `/api/v1/latest`, or the `/health` HTTP status. Each sector has its own flags in `snapshot["sectors"][sector]`.
- `RETIRED_CATEGORIES`: the old industry-profile keys (`chip_fab_util`, `chip_memory_prices`, `chip_lead_times`, `chip_wafer_prices`, `aero_metals`, `aero_orders`, `aero_production`, `aero_ppi`). Their DB rows stay untouched and are never read; old snapshots are stripped at startup. Never reuse these keys.

### Anchored scale (scoring/anchors.py)

Every "level" input is transformed (`identity`, `log`, or `log_real` = log of the CPI-deflated price, CPIAUCSL to the reference month in `SCORE_ANCHORS["cpi_reference"]`, currently 2025-12), then mapped piecewise-linearly:

- **100** = healthiest 5% of pre-2020 history (5th or 95th percentile by direction)
- **80** = pre-2020 median ("normal")
- **0** = worst monthly mean on record through 2025, or a cited reference (tariff burden: 19.8%, USITC 1933)

Clipped to 0–100. `anchored_score` raises `ValueError` on non-finite input or non-monotone anchors; `get_anchor(key)` raises `RuntimeError("no anchor for <key>")` at fetch time. Anchors are FROZEN in `data/score_anchors.json` (per input: transform, direction, best/normal/worst, baseline, worst_basis, source). The file also holds `chokepoint_weights`, `chokepoint_baseline`, `prices_paid_stats`, `port_throughput_share`, `waterways`. Chokepoints and physical are event scores (normal ≈ 100), so with every input normal the composite is about 84.

### Freshness (config.FRESHNESS, data/providers/readings.py)

- Age is measured from the period END (`period_end`: month end for monthly, week-ending date for weekly, the day for daily). FRED dates monthly data on the 1st, so always convert.
- Each input has `(stale_after_days, drop_after_days)`. Past stale → `status="stale"`; past drop → `"missing"`.
- `blend_inputs` drops missing inputs and renormalizes the category's input weights; the category is stale if any used input is stale. All inputs missing → the provider raises `no_inputs_error(readings, msg)`: `InputsExpired` (a `RuntimeError` subclass) when at least one input returned data and every such input is past its drop window, otherwise a plain `RuntimeError` (fetch or parse failure).
- `CATEGORY_DROP_AFTER_DAYS`: how long a category whose provider failed to fetch may show its last stored score before exclusion (an `InputsExpired` category is excluded at once) (supply_chain 150, chokepoints 42, energy 30, tariffs 150, geopolitical 42, freight 200, inputs 150, physical 9). Sector categories use `SECTOR_DROP_AFTER_DAYS` (150); every sector input is `(75, 150)` in `FRESHNESS`.
- `PUBLICATION_LAG_DAYS` dates history by when the site could have known a value (gscpi 5, tsifrght 80, prices_paid 0, imf_monthly 35, dts 1, bopgimp 35, gpr 7, tpu 7, rail_volume 5, chokepoint_flow 4, boj_cgpi 12, g17 16, census_m3 35, bls_ppi 15). The `gpr` and `tpu` entries are unused: GPR and TPU history use the files' own dates (no shift), because the file is the publication.

### Health Tiers (higher score = healthier)

```python
HEALTH_TIERS = [
    {"min": 80, "max": 100, "label": "Healthy",  "color": "#3d9b6e"},
    {"min": 60, "max": 79,  "label": "Stable",   "color": "#c4a35a"},
    {"min": 40, "max": 59,  "label": "Stressed", "color": "#c47a3a"},
    {"min": 0,  "max": 39,  "label": "Critical", "color": "#c44d5f"},
]
```

The map uses separate high-contrast colors (`MAP_HEALTH_COLORS`, `MAP_RISK_SCALE`); tier thresholds still come from `HEALTH_TIERS`.

### Composite Calculation (scoring/engine.py)

```python
composite = sum(weights[cat] * scores[cat] for cat in weights)   # weights renormalized by the caller on exclusion
return float(np.clip(composite, 0.0, 100.0))
```

The composite is stored in the snapshot as `composite`. Every reader (`index_summary`, `/api/v1/latest`, `/api/v1/newsletter-data`, newsletter, CSV) uses `snapshot_composite(data)`, which returns the stored value and only recomputes for an old snapshot with no `composite` key (None when a weighted category is missing).

---

## Provider Contract

### BaseProvider Interface (data/providers/base.py)

```python
class BaseProvider(ABC):
    category: str = ""  # A key in CATEGORY_WEIGHTS or in a SECTORS[...]["weights"]

    @abstractmethod
    def fetch_current(self) -> tuple[float, dict]:
        """Return (score: 0–100 where 100=healthiest, metadata: dict). Raise RuntimeError if no input is usable."""

    @abstractmethod
    def fetch_history(self, days: int) -> pd.Series:
        """Return real recomputed scores indexed by pd.DatetimeIndex, dated by publication lag"""
```

A provider whose inputs are all missing raises `RuntimeError`. It NEVER returns a neutral constant; the aggregator decides the fallback. Non-finite input values count as missing (`InputReading` turns a NaN score into `status="missing"`). An HTTP 200 with an empty or reshaped payload must raise, never score 0 or 100.

### Required Metadata Keys

```python
{
    "source": "API name",
    "raw_value": "123.45",
    "raw_label": "What raw_value represents",
    "description": "Why this affects supply chains...",
    "calculation": "Score = formula...",
    "updated": "2026-10-22 15:30:00",      # wall clock of the fetch
    "as_of": "2026-09-30",                 # ISO date of the OLDEST input used
    "is_stale": False,
    "inputs": [                            # inputs_metadata(readings)
        {"name": "gscpi", "score": 52.5, "as_of": "2026-09-30", "status": "live",
         "source": "...", "raw_value": "..."},
    ],
}
```

The aggregator adds `score`, `tier`, and for failures `is_fallback`, `stored_on`, `error`. A category served from its last stored score has `as_of: None`, `stored_on: <date>`, `is_stale: True`, `is_fallback: True`.

### Provider-Specific Patterns

Input keys are canonical across config, anchors, readings and metadata: `gscpi`, `chokepoint_flow`, `brent`, `ulsd`, `ttf`, `ttf_monthly`, `tariff_burden`, `tpu`, `gpr`, `geo_register`, `tsifrght`, `rail_volume`, `prices_paid`, `copper`, `aluminum`, `copper_monthly`, `aluminum_monthly`, `hazards`, `mississippi`. Sector inputs: `boj_memory`, `boj_logic`, `fab_util_3344` (Semis); `aero_caputl`, `aero_inv_ship`, `ppi_ti_mill`, `ppi_ni_mill`, `ppi_ti_forge`, `ppi_nonferrous_forge`, `ppi_steel_invest_cast` (Aero).

**Supply chain**: latest GSCPI month, anchored (lower better; baseline 1998–2019; worst 2021-12). BDRY (double-counts the Baltic Dry Index inside GSCPI) and WEI are hover context only. The NY Fed file is a vintage matrix (rows are data months, columns are releases; each month reads its newest release). `gscpi_client` accepts only the date formats the file has used: column headers `Jan-22`, Excel serials or `1/1/2022`, row labels `30-Sep-1997` or `30-Sep-97` (`_VINTAGE_FORMATS`, `_ROW_DATE_FORMATS`).

**Chokepoints**: PortWatch `Daily_Chokepoints_Data`. Per corridor, ratio = 7-day mean of daily transits / mean for the same calendar month over 2022-01..2023-10 (`SCORE_ANCHORS["chokepoint_baseline"]`). Red Sea = the worse of Bab el-Mandeb and Suez. Cape of Good Hope is context only. `Score = 100 − CHOKEPOINT_SEVERITY×100 × Σ(tonnage weight × (1 − min(ratio / CHOKEPOINT_DEADBAND, 1)))`, clipped (severity 3, deadband 0.90). Weights in `SCORE_ANCHORS["chokepoint_weights"]` (Malacca .26 … Panama .03). Credit "Sources: UN Global Platform; IMF PortWatch" wherever its data appears (`chokepoints.CREDIT`).

**Energy**: legs Brent (`DCOILBRENTEU`, live `BZ=F`) 35%, NY Harbor ULSD (`DDFUELNYH`, live `HO=F`) 40%, TTF 25% (live `TTF=F` × `EURUSD=X` / 3.412 → $/MMBtu, accepted only if both quotes are ≤ `TTF_LIVE_MAX_AGE_DAYS` (5) old and the result is within `LIVE_SCALE_RATIO_BOUNDS` of the latest IMF monthly value; else IMF monthly `PNGASEUUSDM` as `ttf_monthly`). Brent/ULSD live value = official spot × (Yahoo last / Yahoo close on the spot date) via `markets.scale_live`; skipped (official used, metadata says so) if the quote predates the spot date or the ratio is outside `LIVE_SCALE_RATIO_BOUNDS` (0.5–2.0). Each leg: log real price, anchored (1990–2019; TTF 1992–2019). Spike penalty per leg: 0 at a +20% real 91-day rise, 15 points at +82%, weighted like the leg, subtracted after blending. Cost gauge, not demand. WTI, Brent–WTI spread and ULSD crack are context.

**Tariffs**: 0.6 burden + 0.4 TPU. Burden = 3-month sum of DTS customs deposits for months m+1 / 3-month sum of `BOPGIMP` imports for months m (deposits lag imports about a month). Gross of IEEPA refunds. Anchors: normal = pre-2018 median (≈1.84%), zero = 19.8% (USITC, 1933). TPU = 30-day mean of the daily Caldara et al. index (min 20 obs), log, anchored on monthly TPU 1985–2019. `EPUTRADE` is hover context only.

**Geopolitical**: 30-day mean of the daily GPR (min 20 obs), log, anchored on monthly GPR 1985–2019 (zero = record month 2001-10). Optional blend with the stored register score at `GEO_REGISTER_WEIGHT` (0.0). Headlines feed nothing. History is the GPR series at the file's own dates.

**Freight**: 0.5 TSIFRGHT YoY (12 months) + 0.5 rail YoY (STB EP 724 originated carloads + intermodal Containers/Trailers, 4-week mean vs the 4-week mean 52 weeks earlier). Rail anchors are fitted on FRED `RAILFRTCARLOADSD11 + RAILFRTINTERMODALD11` monthly YoY 2001–2019 (the weekly STB history starts 2017); the live reading is the weekly STB YoY. Demand gauge: contraction is bad.

**Inputs**: 0.5 prices paid + 0.25 copper + 0.25 aluminum. Prices paid = mean of per-survey z-scores (each against its own 2004–2019 mean/sd in `SCORE_ANCHORS["prices_paid_stats"]`) for Philadelphia `PPCDFSA066MSFRBPHI`, Empire `PPCDISA066MSFRBNY`, Dallas `PRMSAMFRBDAL`. Kansas City is omitted (no stable file or FRED series; would need HTML scraping). Metals: IMF `PCOPPUSDM` / `PALUMUSDM`, live `HG=F` (×2204.62 $/lb→$/mt) and `ALI=F`, log real, anchored 1992–2019; the monthly value is used as `*_monthly` when live fails. Delivery times are context.

**Physical**: 2/3 hazards + 1/3 Mississippi (`PHYSICAL_WEIGHTS`). Hazards: GDACS Orange/Red TC, FL, EQ, VO events active today; an event within `HAZARD_RADIUS_KM` (TC 450 km, a judgment; FL 100, EQ 150, VO 50) of a port costs `HAZARD_SCALE` (5000) × port throughput share × level points (Orange 0.5, Red 1.0); score = 100 − total, clipped. Mississippi at St. Louis (USGS 07010000): 100 at ≥ the gauge's historical 10th percentile (0.535 ft), linear to 0 at the record low (−5.32 ft). Kaub is stored in `gauge_readings` once per UTC clock hour (cache marker `kaub_stored_v1` names the hour, kept `KAUB_STORE_INTERVAL_SECONDS`), so its write falls in the same cycle as the hourly score write; never scored. There is no Panama Canal Gatun Lake input: the Panama Canal Authority data page asks for written consent before redistribution, and Panama disruptions are already measured by IMF PortWatch Panama Canal transits in Chokepoints.

**Weather (map only)**: continuous linear deductions averaged per port, not part of the composite:
```python
score = 100.0
score -= _wmo_deduction(wmo_code)      # Up to -30 (thunderstorm)
score -= _wind_deduction(gust_kmh)     # Linear ramp 10–80 km/h on GUSTS, max -30
score -= _precip_deduction(precip_mm)  # DAILY total, linear ramp 0–50 mm, max -25
score -= _temp_deduction(temp_c)       # Extremes both ends, max -15
return max(0.0, min(100.0, score))
```

**Semis** (`data/providers/semis.py`, one input per category, all lower is better):
- `semis_memory_prices`: YoY % of the BOJ CGPI import price index, MOS memory ICs, contract-currency basis (`PRCG20_2500850005`, monthly from 2000). Baseline 2001–2019; zero = +57.4% (2025-12), the plain v2 rule with no override, so the category reads 0 whenever YoY is above that (it is +316% in the Sep 2026 data). Disclosed on /docs.
- `semis_logic_prices`: same for MOS logic ICs (`PRCG20_2500850004`).
- `semis_fab_utilization`: Fed G.17 capacity utilization, NAICS 3344 (FRED `CAPUTLG3344S`, from 1972), level %. Lower is better (spare capacity); weak-demand slack is not separated out.
- An unmeasurable latest month (non-finite level, or a year-earlier base that is missing or not positive) is skipped: the category reads the newest measurable month, dated by that month's end, and freshness ages it from there (stale, then `InputsExpired`). Aero differs: an unmeasurable latest month makes that Aero input missing.
- The two BOJ categories set `credits_boj`; `semis.BOJ_CATEGORIES` lists them. Their description (also when the aggregator serves a stored fallback, `_stored_fallback_metadata`), CSV rows and the API `sectors.semiconductor.terms` carry `config.BOJ_CREDIT`. Fab utilization is Federal Reserve data and does not.

**Aero** (`data/providers/aero.py`, equal-weight mean of the inputs present, all FRED, US government data):
- `aero_throughput`: G.17 capacity utilization NAICS 3364-9 (`CAPUTLG3364T9S`), higher is better. The series starts in 1948, but its baseline and record low are counted from 1972 (`SECTOR_RECORD_START` in `compute_anchors.py`; zero = 2020-04, not 1950-03).
- `aero_flow`: log(nondefense aircraft inventories `ANAPTI` / 3-month mean of shipments `ANAPVS`), lower is better. A month whose 3-month shipments mean is not positive is missing, never an extreme score.
- `aero_mill_prices`: PPI YoY, titanium mill shapes `WPU102505` and nickel-alloy mill shapes `WPU102504`, lower is better.
- `aero_forge_cast`: PPI YoY, titanium forgings `PCU33211233211242`, nonferrous forging `PCU332112332112`, steel investment castings `PCU3315123315120`, lower is better.
- Order backlog is not scored (ambiguous direction).

Sector FRED reads use `SEMIS_FRED_LOOKBACK_DAYS` / `AERO_FRED_LOOKBACK_DAYS` (3 years). History is each month's score dated by period end + publication lag, carried forward until past its drop window (`readings.monthly_daily`).

**Bank of Japan API** (`data/sources/boj.py`): `GET https://www.stat-search.boj.or.jp/api/v1/getDataCode?format=json&lang=en&db=PR01&startDate=200001&code=<CODE>`, one request per series. A good reply is reused for `BOJ_CACHE_SECONDS` (24 h, `boj_<code>_v1`). A request error or unusable reply is re-raised and recorded for `BOJ_FAILURE_RETRY_SECONDS` (6 h, `boj_<code>_failed_v1`); until then every call raises `RuntimeError` without contacting BOJ, so an outage is not retried every 5-minute cycle (the category serves its stored fallback). Both results are also kept in memory (`boj._MEMORY`), so `fetch_history` reuses the series `fetch_current` just fetched even if the disk write fails. The disk cache is lost on a Render deploy, so a cold start can add a request: access is normally, not strictly, once a day. BOJ asks for light use: never poll it more often, never lower either TTL. `parse_series` raises on any HTTP 200 that is not the full monthly series asked for (STATUS ≠ 200, wrong `SERIES_CODE`, missing `VALUES`, non-null `NEXTPOSITION`); such a reply is never cached as data. Terms (`https://www.stat-search.boj.or.jp/info/api_notice_en.pdf`):
- The credit line `config.BOJ_CREDIT` must appear verbatim wherever BOJ-derived scores are shown (/docs, the category hover, the CSV, the API terms). `config.BOJ_COMMERCIAL_NOTE` is the one reuse sentence that follows it in the API terms, the Semis CSV rows and /docs; never retype it.
- Commercial use (ads, a paid API or paid tier) needs the Bank of Japan's permission IN ADVANCE. Ask before monetizing the site in any way.
- BOJ asks to be told about services built on its API; Will sends that notice (draft: `docs/superpowers/plans/2026-10-23-boj-api-notice-email.md`).

**FRED access**: `fetch_fred_series(id, lookback_days)` (cache key includes the window: `fred_<ID>_<days>d`) for runtime with trimmed windows (`*_FRED_LOOKBACK_DAYS` = 3 years); `fetch_fred_full(id)` only for `compute_anchors.py`. Runtime never downloads decades of history.

### Error Handling

Provider failures never crash the app, and never produce a made-up score:
```python
# data/aggregator.py
stored = None if cat in expired else _recent_stored_score(cat, today)
# expired: the provider raised InputsExpired; otherwise the last daily_category_scores row
# younger than CATEGORY_DROP_AFTER_DAYS
if stored:
    current_scores[cat] = stored_score          # metadata: is_fallback, is_stale, stored_on
else:
    excluded_categories.append(cat)             # composite renormalizes the rest
```

Flags: `metadata["is_fallback"]` / `is_stale`, snapshot keys `degraded`, `fallback_categories`, `excluded_categories`, `stale_categories`, a "fallback" or "stale" tag in the category table, `/api/v1/latest`, `/health`, and the CSV status column. Fallback scores are never written to the daily score history.

---

## Caching (data/cache.py)

### Core API

```python
get_cached(key, ttl=3600)           # Returns None if missing or expired
set_cached(key, data)                # Atomic: temp file → fsync → os.replace
get_cached_dashboard()               # 24h TTL (stale data > no data)
set_cached_dashboard(data)           # Converts Pandas types to JSON-safe
dashboard_to_safe_dict(data)         # JSON-safe copy (also used for the DB snapshot)
reconstruct_dashboard_state(data)    # Rebuilds Pandas types from JSON
```

### TTL Defaults

| Data | Key | TTL |
|------|-----|-----|
| RSS article snapshot | `rss_articles_bounded_v1` | 5 min |
| FRED series | `fred_<ID>_<days>d` / `fred_full_<ID>_v1` | 1 hour |
| NY Fed GSCPI | `nyfed_gscpi_monthly_v3` | 6 hours (stale copy reused up to 60 days if the download fails; a file that downloads but cannot be read raises instead) |
| PortWatch daily chokepoints | `portwatch_daily_v1` | 6 hours, then topped up with the newest days plus `PORTWATCH_OVERLAP_DAYS` (14), or the whole window once every `PORTWATCH_FULL_REFRESH_SECONDS` (24 h) for revisions of older days. If that fails the saved copy is served, up to 42 days old, and aged by its own as-of date |
| PortWatch traffic pane | `portwatch_chokepoints_v1` | 6 hours (stale copy up to 3 days) |
| PortWatch pane baseline | `portwatch_baseline_v1_<month>` | 30 days |
| PortWatch failure marker | `portwatch_failed_v1` | after a failure no request for `PORTWATCH_FAILURE_RETRY_SECONDS` (30 min) where a saved copy can be served; without one every cycle tries again. Its per-minute quota (error 429) can be used up by other clients |
| DTS customs deposits | `dts_customs_v1` | 12 hours |
| TPU workbook | `tpu_v1` | 12 hours |
| GPR daily / monthly | `gpr_daily_v1` / `gpr_monthly_v1` | 12 hours |
| STB rail weekly | `stb_rail_weekly_v1` | 12 hours |
| GDACS events | `gdacs_events_v1_<year>H<n>` | 6 hours for the current half-year chunk, 30 days for settled chunks |
| St. Louis gauge | per-window key (`stl_stage_v1_<start>`) | 6 hours |
| Weather (port batch, map) | `weather_batch_ports_v3` | 4 hours |
| Market data pane | `raw_market_data_v2` | 1 hour |
| Bank of Japan series (Semis) | `boj_<code>_v1` / `boj_<code>_failed_v1` | `BOJ_CACHE_SECONDS` 24 hours; after a failure no request for `BOJ_FAILURE_RETRY_SECONDS` 6 hours (BOJ terms: keep access light) |
| News payload (alerts, briefing, report) | `NEWS_BRIEFING_CACHE_KEY` (`newsapi_briefing_v19`) | usable up to `NEWS_CACHE_MAX_AGE_SECONDS` (7 days); RSS re-read every `NEWS_RSS_REFRESH_SECONDS` (1 h; new headlines appended unscored, no Claude call), incremental scoring every `NEWS_AI_REFRESH_SECONDS` (6 h; also scores those unscored headlines), full run (web search, briefing, report) every `AI_CACHE_TTL_SECONDS` (24 h), tracked inside the payload |
| Port summaries | `ai_port_summaries_v6` | `AI_CACHE_TTL_SECONDS` (24 hours) |
| Disruption register score | `disruption_register_v1` | `AI_CACHE_TTL_SECONDS` (24 hours) |
| Failed Claude call | `*_failed_v1` | retried after `AI_FAILURE_RETRY_SECONDS` (1 hour) |
| Dashboard snapshot | | 24 hours |
| Long index history (`/history`) | `index_history_long_v1` (`config.HISTORY_CACHE_KEY`) | Read from the database once per UTC day; a disk copy is shown at startup up to `HISTORY_CACHE_MAX_AGE_SECONDS` (2 days) old. Not part of the dashboard snapshot |

### Critical Rules

- Cache keys are versioned. Bump the version to bust stale cache on schema changes; new keys end in `_v1`
- Always use `set_cached()` / `_write_text_atomic()`, never write cache files directly
- Cache dir: `data/.cache/`
- Only `fallback_snapshot_safe.json` is committed to git. The app never rewrites it; refresh it with `python scripts/refresh_fallback_snapshot.py` and commit

---

## Aggregator (data/aggregator.py)

### Parallel Execution

```python
_FETCH_TASKS = RefreshTasks(max_workers=3)    # data/runtime.py; one outstanding job per task key, reused across cycles
_SECTOR_TASKS = RefreshTasks(max_workers=2)   # the 7 sector providers only, so a hung sector job never starves Global
# Provider deadlines counted from cycle start: PROVIDER_TIMEOUT_SECONDS 45, overrides physical 150, freight 150,
# sector providers SECTOR_PROVIDER_TIMEOUT_SECONDS 60, overrides aero_forge_cast 120, aero_mill_prices 90
# (SECTOR_PROVIDER_TIMEOUT_OVERRIDES: 3 and 2 FRED calls at 15 s each plus the CSV fallback)
# news 240 s, market 30 s, chokepoint traffic 30 s, port summaries 240 s
# The register is collected only if already finished (never delays the composite)
```

Freight and physical run last among the global providers in `_PROVIDERS` so the fast providers finish inside their 45 s first; the sector providers follow and run on `_SECTOR_TASKS`. The aggregator collects the global provider futures first and the sector futures last (after news, market and port summaries), so a hung sector job never delays the global collection past the global deadlines. Sector failures take the same stored-fallback / exclusion path as global ones (`_drop_after_days` gives them `SECTOR_DROP_AFTER_DAYS`), but an excluded sector category is never added to the global `excluded_categories`.

### Series Alignment (critical for sparklines)

```python
dates = pd.date_range(end=today, periods=HISTORY_DAYS, freq="D")
aligned = hist_series.reindex(dates, method="ffill")
aligned.iloc[-1] = current_score  # Force last point = today's live score
```

This prevents sparklines from showing yesterday's stale value as today.
Dates BEFORE the first real observation stay NaN — never backfill them with
the current score; charts must render unmeasured history as a gap. A failed
category gets an all-NaN history.

### Map Markers

Per port: 0.6 × the index composite + 0.4 × the local weather score (composite alone if weather is missing; weather alone if there is no composite; no marker if both are missing), minus Claude's per-port `disruption_penalty` (clamped 0–50) from the port summaries. Headlines are not matched to ports and never appear in the port hover (removed 2026-10-23 at Will's request: a headline can say anything, including a question). The port keyword lists and `keyword_in_text` in `ports_data.py` remain but nothing scores with them. 37 ports total. Generated in `_derive_map_markers()`. There is no regional profile and no structural vulnerability penalty.

### Post-Processing

- `daily_history` from `_stored_daily_history()`: `get_daily_category_scores(91)`, the last 91 days plus today (92 dates) (see Snapshot Structure), read from the database once per UTC clock hour and answered from memory for the other cycles (`aggregator._once_per_hour`; a failed read is retried next cycle); `RETIRED_CATEGORIES` rows are dropped. The stored-score fallback lookup (`_recent_stored_score`) is remembered per category the same way
- The long history for `/history` is loaded by `aggregator._refresh_long_history()` right after the daily-history read: `_once_per_hour("long_history", long_history.refresh_if_due)`, so it runs in the first cycle of the hour, and `refresh_if_due()` reads the eight global category rows from `config.HISTORY_START_DATE` only when memory holds no copy made on today's UTC date (a disk copy made today is used instead of the database). A failed or empty read keeps the previous copy and is retried in the next hour's first cycle. `app.py` calls `long_history.prime_from_disk()` once at startup (no database). Request handlers call `long_history.get()`, which is memory only
- `sectors` built by `_sector_block()` per sector: index, tier, coverage, degraded and its own stale / excluded / fallback lists
- Disruptions on one 0–100 impact scale: measured (non-fallback) global categories scoring < `DISRUPTION_SCORE_THRESHOLD` (70) with impact = 100 − score, plus high-severity headlines with impact = |severity| × 10
- Measured (non-fallback) daily scores, global and sector, persisted via `record_daily_scores()` (at most hourly), plus `geo_register` when the register produced a score. The composite goes to `daily_scores` only when no weighted category is excluded (stale is fine)
- Dashboard snapshot saved to the database via `save_dashboard_snapshot()` (at most hourly, skipped when a weighted category is excluded or on a fallback)

---

## Dashboard Snapshot Structure

The `_DATA_CACHE` dict returned by `aggregate_data()`:

```python
{
    "last_updated_utc": "2026-10-22T15:30:00Z",
    "dates": pd.DatetimeIndex,                       # 90 daily dates
    "daily_history": dict,                           # {"dates": ["YYYY-MM-DD", ...], "scores": {cat: [float | None, ...]}}, last 91 days plus today (92 dates), stored daily scores
    "category_history": dict[str, pd.Series],        # 8 global + 7 sector categories (all-NaN for a failed one)
    "current_scores": dict[str, float],              # present global and sector categories; an excluded one is ABSENT
    "composite": float | None,                       # stored composite, weights renormalized over present weighted categories
    "category_metadata": dict[str, dict],            # one per category (see Required Metadata Keys)
    "map_markers": list[dict],                       # 37 ports: name, lat, lon, score, description
    "alerts": list[dict],                            # timestamp, severity (None when unscored), title, body, category, sentiment, url, source
    "news_scoring": str,                             # "Claude", "Claude (stale)", "Unscored" or "" (news failed)
    "briefing": str,                                 # AI-generated bullet points
    "full_report": str,                              # Markdown report
    "disruptions": list[dict],                       # event, region, impact_score, categories, started, status
    "provider_errors": dict[str, str],               # category -> error message
    "market_data": dict,                             # 13 quotes (energy, shipping, materials, macro): price, prev, symbol, group, change_pct
    "chokepoints": dict | None,                      # PortWatch traffic pane data
    "degraded": bool,                                # True if any GLOBAL category is on a fallback or excluded
    "fallback_categories": list[str],                # global categories showing their last stored score
    "excluded_categories": list[str],                # weighted categories left out of the composite
    "stale_categories": list[str],                   # present global categories with is_stale metadata
    "sectors": dict,                                 # {"semiconductor": {...}, "aerospace": {...}}: index (None below
                                                     # min_categories), tier, coverage, degraded, stale_categories,
                                                     # excluded_categories, fallback_categories (that sector's only)
}
```

---

## UI Patterns (components/)

### Styling

- Terminal look: pure black page (`#000000`), panes `#07090C`, 1px `#1D232B` rules between panes, square corners, no shadows. Amber `#FFB020` for pane titles and focus rings, text `#F2F4F7`, dim text `#8A94A3`
- Tokens live as `:root` custom properties in `assets/terminal.css` (it also maps Bootstrap's `--bs-*` variables to them)
- Tier colors for the UI are `TIER_COLORS` in `components/terminal_data.py`: Healthy `#35D07F`, Stable `#F5C542`, Stressed `#FF8A3D`, Critical `#FF4D5E`. `config.HEALTH_TIERS` keeps its own colors for the newsletter and stored metadata. `config.COLORS` is the old palette, still used by the newsletter email
- Fonts: JetBrains Mono for numbers, labels, tables and chrome; Inter for headlines and prose. Loaded from Google Fonts in `app.py`, `/report` and `/docs`
- Dash Bootstrap Components (default theme, `data-bs-theme="dark"`) is still loaded for the modal, popover, tooltip and select, restyled by `terminal.css`
- Responsive: desktop grid is `300px | 1fr | 300px`; at 1100px and below it is two columns; at 760px and below it is one column for phones, ordered header, sign-up bar, readout, map, briefing, then the rest (CSS `order`, Will's call 2026-11-08). On desktop the right column is the Briefing in the top row beside the map and Markets in the second row beside Categories (Will's call 2026-11-13); at two columns the Briefing sits left of Markets; the phone order after the briefing is chokepoint traffic, Markets, Categories, Headlines
- The world map uses `dragmode="pan"` on desktop. `assets/terminal.js` turns off map drag and scroll zoom on phones and touch screens so swipes scroll the page. A tap on a port still shows its hover box

### Terminal panes (layout.py, terminal.py)

- Header: brand, tab switch (Global / Semis / Aero; id `profile-switch`, values from `config.TABS`), updated label, Methodology link, History link, API button, CSV button, Subscribe button
- Sign-up bar (`build_signup_bar`, full width under the header): FREE badge, pitch, email box, "Sign up free", close. Ad links point at the dashboard and this bar collects the email. A signup from the bar or the header popover sets the local store `signup-done`, and so does arriving from the daily email (its dashboard link carries `utm_source=newsletter`, `send_newsletter._dashboard_url`); the close button sets `gsci-signup-closed` in localStorage; `assets/terminal.js` reads both before Dash renders and hides the bar on later visits
- Readout: index value and tier, change vs yesterday, sparkline with a 7D / 30D / 90D range selector, per-category list. On Semis or Aero it shows that sector's index ("Semis index"); below coverage it shows "Not enough data" with no tier or change. The sparkline breaks at missing days (no line across a gap)
- Map, markets, chokepoints, headlines and briefing are the same on every tab
- Map pane, Markets pane, chokepoint traffic (with the PortWatch credit), Briefing pane with a "Read full report" link. On phones (760px and below) the readout's chokepoint list is hidden and a copy in its own pane (`#choke-phone`, refreshed with the map) shows below the map
- Headlines: sorted HIGH, then MED, then LOW, newest first within each; unscored headlines show no severity. Search, severity and topic filters
- Category table: weight, score bar (today) with a tick (yesterday), today, yesterday, change, effect on the index (change x weight), 30-day sparkline, source with an excluded / fallback / stale tag. On a sector tab it lists only that sector's categories at their equal weights, with flags from the sector block. Hover or focus a category name, or tap it on a phone, for each input with its as-of date and status, raw value, description and calculation. A stored fallback shows its storage date, never as the data date
- Subscribe is a small popover (Escape closes it). API info is a modal
- Filters, trend range and tab persist for the browser session (`persistence_type="session"`)

### Terminal data rules (terminal_data.py)

- All dates are UTC. "Today" is the UTC date of `last_updated_utc`; "yesterday" is exactly the previous UTC date in `daily_history`. If that date is missing, the value shows "–" (no nearest-day guess)
- Today's value always comes from `current_scores`, since the stored history is read before today's hourly write
- `index_summary` leaves out a category with no current score and renormalizes, like the composite; yesterday uses the same categories and weights
- A past day in `index_history` is blank unless every category has a stored score for it (Global)
- Sector tabs: today is `snapshot["sectors"][key]["index"]`; a past day (yesterday and the sparkline) is the equal-weight mean of the sector categories stored that day, or None below `min_categories`. A sector change vs yesterday is shown only when the same categories are present both days
- Missing history stays a gap. Never fill it

### Callbacks (app.py, components/workspace_callbacks.py)

- `profile-switch` writes `profile-store` (a tab key; `tab_key()` maps anything unknown, such as an old `"baseline"`, to `"global"`); the readout and category table rebuild from `profile-store`, the refresh interval, and `trend-range`
- The refresh interval also updates the map, quotes, briefing, updated label and the interval itself (`prevent_initial_call=True`, because `serve_layout` already rendered those panes)
- News callback filters by search text, severity and topic; CSV callback downloads the selected tab as `gscindex-<tab>.csv` (score, nominal weight, weighted points, status, as_of, source, credit; sector exports add an `inputs` column)
- `app.py` holds the API modal toggle and the two subscribe handlers, header popover and sign-up bar (`_subscribe`: `share.valid_email`, then `add_subscriber(email, signup_source(search))`)
- All callbacks read from `_DATA_CACHE` — never trigger fetches
- Use `dash.no_update` to skip outputs that shouldn't change

---

## API Endpoints

```
GET  /api/v1/latest              # Public, methodology_version 2 (shape below)
GET  /api/v1/newsletter-data     # Admin: current_scores, briefing, composite_index (stored composite), index_change (the readout's change vs yesterday)
GET  /api/v1/admin/subscribers   # Admin: Authorization: Bearer ADMIN_TOKEN
GET  /unsubscribe?t=TOKEN        # Confirmation page (does not unsubscribe; mail scanners prefetch)
POST /unsubscribe?t=TOKEN        # Unsubscribes; also serves RFC 8058 one-click
GET  /docs, /report              # Public pages
GET  /history                    # Public: the Global index for every day since config.HISTORY_START_DATE, from memory only
GET  /history.csv                # Public: date, index, the eight category scores, credit (503 while the history is loading)
POST /history/signup             # Daily-email sign-up from the history page; limited to config.HISTORY_SIGNUP_RATE_LIMIT per visitor IP
GET  /robots.txt, /sitemap.xml   # Crawlers (config.SITE_URL, config.SITEMAP_PATHS)
GET  /og.png                     # 1200x630 share card from the in-memory snapshot, rendered once per snapshot
GET  /health                     # Monitoring (fields below)
GET  /healthz                    # Alias for /health
```

`/api/v1/latest`:

```python
{
    "methodology_version": 2,
    "timestamp": "2026-10-22T15:30:00Z",
    "composite_index": 47.3,              # snapshot_composite(): the stored one (renormalized under exclusion)
    "categories": {                       # the 8 global weighted categories only (excluded → score None)
        "supply_chain": {"score": 52.5, "weight": 0.2, "as_of": "2026-09-30", "stored_on": None,
                         "source": "...", "is_stale": False, "is_fallback": False, "inputs": [...]},
    },
    "degraded": False,
    "fallback_categories": [], "excluded_categories": [], "stale_categories": [],
    "disruptions": [...], "map_markers": [...],
    "sectors": {                          # api.routes.sector_objects; never part of the global fields above
        "semiconductor": {"index": 50.2, "tier": "Stressed", "coverage": 3, "min_categories": 2, "degraded": False,
                          "fallback_categories": [], "excluded_categories": [], "stale_categories": [],
                          "categories": {...},   # same category objects, sector weights
                          "terms": "<BOJ_CREDIT> <BOJ_COMMERCIAL_NOTE> Fab utilization is Federal Reserve G.17 data, ..."},
        "aerospace": {..., "terms": "CC-BY-4.0. Credit: Federal Reserve Board (G.17) ..., U.S. Census Bureau (M3) ..., U.S. Bureau of Labor Statistics (PPI) ..."},
    },
    "meta": {"source": "Global Supply Chain Index", "license": "CC-BY-4.0", "documentation": "https://gscindex.com/docs",
             "credits": ["Sources: UN Global Platform; IMF PortWatch"]},   # chokepoints.CREDIT
}
```

`weight` is nominal. Under an exclusion the listed weights times scores do not equal `composite_index`. A snapshot without a `sectors` block (saved before the sector indexes) gives each sector index None, coverage 0, degraded True. Global data stays `"license": "CC-BY-4.0"`; sector reuse terms are in `api.routes.SECTOR_TERMS`.

Admin auth accepts only the `Authorization: Bearer` header (no query-string token), compared in constant time.

Rate limits (`API_RATE_LIMIT = "500 per hour;2000 per day"`) apply to the `/api/v1/*` blueprints only, keyed on `CF-Connecting-IP` (falls back to the socket address), in-memory storage. The one other limited route is `POST /history/signup` (`HISTORY_SIGNUP_RATE_LIMIT` = "5 per minute;30 per hour", same key). Dash pages, callbacks, `/health`, `/history`, `/history.csv` and `/unsubscribe` are not limited.

Health: fields `state`, `now_utc`, `is_fresh`, `has_data`, `last_updated_utc`, `data_age_seconds`, `last_fetch_status`, `last_fetch_error` (exception class name only), `last_fetch_duration_seconds`, `fallback_categories`, `stale_categories`, `excluded_categories` (global only), `sectors` (`{sector: {"degraded", "coverage"}}`; a missing block reads degraded, coverage 0), `status_message`, `update_interval_seconds`, `process_memory`. A sector outage never changes `state` or the HTTP status. HTTP 200 `warming_up` (no successful fetch since boot and the current fetch has run ≤10 min), HTTP 200 `healthy`, HTTP 503 `degraded` (no data, data > 30 min old, or a fetch running > 10 min).

Share tags and analytics: `api/share.py` adds Open Graph and Twitter tags (title with today's Global index and tier; image `/og.png?v=<snapshot time>` so LinkedIn and X refetch after each update) to the HTML of `config.SITEMAP_PATHS` only, plus the cookieless Cloudflare Web Analytics beacon on requests to gscindex.com or www (never localhost or onrender.com). Never on `/unsubscribe` (its URL carries a token). Card numbers come from `index_summary`, the readout's values.

Security headers on every response: `X-Content-Type-Options: nosniff`, `Referrer-Policy: strict-origin-when-cross-origin`, `X-Frame-Options: SAMEORIGIN`, `Content-Security-Policy: frame-ancestors 'self'`, `Strict-Transport-Security: max-age=31536000; includeSubDomains`, `Permissions-Policy: camera=(), microphone=(), geolocation=()`.

The newsletter (`scripts/send_newsletter.py`) uses `composite_index` from `/api/v1/newsletter-data` (or `snapshot_composite` of the local disk cache) and sends nothing when there is no composite. The email is the news briefing only, in the Terminal colors: the stories, a "See today's index" button to the dashboard and a "Forwarded this? Sign up free" footer (`utm_source=forward`). The index, categories and chokepoints stay on the dashboard (Will's call, 2026-11-07). The subject is the lead headline plus the index and its change (`email_subject`); the preview text is the next two headlines.

The email must not repeat itself (`_build_daily_stories`). It runs once a day and reads the articles published in the last `NEWSLETTER_FRESH_HOURS` (30: a day plus slack); older ones, up to `NEWSLETTER_FALLBACK_HOURS` (72), only top a thin day up to `NEWSLETTER_MIN_ARTICLES` (8) candidates. The stories it sends are stored in `newsletter_stories`, because the cron's disk is empty on every run: an article whose link was sent in the last `NEWSLETTER_MEMORY_DAYS` (7) is never offered to Claude again (`news_selection.drop_sent_articles`, tracking parameters ignored), and those stories are shown to Claude as `already_sent`. A retried run on the same UTC day reuses the stored stories. `--dry-run` stores nothing. Before this (to 2026-12-20) the window was 72 hours with no memory, and 8 of 29 emails repeated a story from the day before, mostly at weekends.

---

## Database (data/database.py)

Lazy dual-backend: resolves PostgreSQL vs SQLite at connection time, not import time. This lets `dotenv` load environment variables first.

Tables:
- `subscribers` (email, subscribed_at, is_active, unsubscribed_at, source). Unsubscribed addresses cannot be re-added from the form. `source` is `utm_source/utm_campaign` from the page URL at signup (`api.share.signup_source`, letters/digits/_/- only), for comparing ad spend with signups
- `daily_scores` (date, score). The composite, written only on days with no excluded weighted category
- `daily_category_scores` (date, category, score). The real measurement history behind trend charts and the stored-score fallback, written at most hourly via `record_daily_scores()`, fallback values excluded. Holds the sector categories too, and the shadow `geo_register` key. Old `RETIRED_CATEGORIES` rows stay untouched and are never read
- `dashboard_snapshot` (id=1, payload, updated_at). Cold-start layer, written at most hourly
- `newsletter_sends` (send_date, email). Stops a retried cron run from emailing someone twice
- `newsletter_stories` (send_date, position, headline, summary, source, url). The stories each daily email carried. A retried run reuses the day's stories (the first save for a date wins), and the last `NEWSLETTER_MEMORY_DAYS` days keep an article from being sent twice
- `disruption_events` (id, title, region, corridors, severity, trade_share_pct, trade_share_basis, opened, updated, closed, evidence, rationale). The Claude register
- `gauge_readings` (date, gauge, value). Kaub (Rhine) levels collected for later study
- `source_copies` (name, payload, updated_at). Last good PortWatch data (`portwatch` row: daily rows and traffic pane, with the time they were downloaded), so a deploy during a PortWatch outage starts from real data. Written by `aggregator._store_portwatch` in the hour's first cycle if there was a new download; read by `_restore_portwatch` only when the disk has no copy, and put back at its real age

### History rebuild

`scripts/rebuild_category_history.py` recomputes the last `--days` (default 92) of category scores for the eight weighted categories and the seven sector categories (`config.SECTORS`), from each provider's `fetch_history`. The composite is written only where all eight global categories have a value; sector categories feed no composite (`daily_scores` is the global index only, and a sector index is computed from its category rows). It does not touch `geo_register` or the retired `chip_*` / `aero_metals|orders|production|ppi` rows. It is dry-run by default (CSV + diff against stored rows in `data/backups/`); `--write` upserts, never deletes, after a verified export of the touched rows, refuses on Postgres unless `CONFIRM_PROD_REBUILD=yes`, and refuses when any category, global or sector, failed or has no value in the window, or when a provider recorded a failed input (`history_input_failures`, reported as `category.input`; the plain `--days` mode too), unless `--allow-partial`. The sector backfill uses `--sectors-only`: only the seven sector categories are fetched and written, no global category row and no `daily_scores` composite row is touched (the live-recorded global history stays as it is), and the backup, COUNT check and partial refusal cover the sector rows only (`scripts/rebuild_category_history.py --sectors-only` for the dry run, add `--write` after review). `scripts/backtest_composite.py` also prints the Semis and Aero indexes at their research episodes (Aero 74.0 / 39.4 / 41.5 / 64.8 / 62.5 at 2019-06, 2020-06, 2022-06, 2023-09, 2024-10), with the coverage rule applied. The global backfill for the history page is `scripts/rebuild_category_history.py --global-only --start YYYY-MM-DD --end YYYY-MM-DD` (dry run; add `--write` after review): the eight global categories and the composite for every date from start to end inclusive (`--end` must be before today; rows after it are untouched), no sector provider called, each provider asked for the days since start plus `EXTRA_FETCH_DAYS` with the FRED lookbacks widened to `backtest_composite.WIDE_FRED_DAYS` for the fetch only. `--write` here also refuses when a stored composite or global row inside the window would get no new value and so keep its old one, and `--start` cannot be combined with `--allow-partial` or `--sectors-only`. Files: dry run `data/backups/rebuild_dryrun_backfill_<date>.csv`, backup `data/backups/category_scores_pre_backfill_<stamp>.csv`. Commands. Local: `DATABASE_URL= GSC_DISABLE_BACKGROUND=1 venv/bin/python scripts/rebuild_category_history.py ...`. Production: the same without `DATABASE_URL=`, plus `CONFIRM_PROD_REBUILD=yes` for `--write`. The script loads `.env` itself, so a run without `DATABASE_URL=` targets production; the summary's first line, `Database: postgres` or `Database: sqlite (<path>)`, shows the target (never the connection string). On Postgres the backfill refuses an `--end` on or after `config.HISTORY_LIVE_FROM_DATE` (dry run too), so live-recorded rows are never rebuilt. A dry run on Postgres reads the stored rows strictly and aborts if the read fails. The failed-input refusal covers the eight global providers only: the Aero and Semis providers do not record failed inputs, so `--sectors-only` is not protected by it. A rebuild shows on `/history` only after the next UTC-day load or a process restart, because the page reads its once-a-day memory copy. Writing to production needs Will's approval in chat after he has seen the dry-run summary. Then refresh `data/fallback_snapshot_safe.json`.

The global backfill for 2019-01-11 to 2026-07-22 was written to production on 2026-11-11: 24,750 rows (2,750 dates times the eight global categories and the composite). It replaced 359 rows from the retired methodology (151 composite rows from 2026-02-22 and 208 category rows from June 2026), which are kept in `data/backups/category_scores_pre_backfill_2026-11-11_185212.csv` on Will's Mac (that folder is not in git). A dry run afterwards showed every row unchanged. The first attempt failed after about 15 minutes with `connection already closed`: `database._upsert_dated` sent one row per round trip inside one transaction and Neon closed the connection; the transaction rolled back and nothing was written. `_upsert_dated` now uses `psycopg2.extras.execute_batch` with `database.UPSERT_PAGE_SIZE` (500) rows per round trip, still one transaction per table, and the same write took about 10 seconds.

---

## AI (data/llm.py, data/ai_analyst.py, data/news_alerts.py, data/register.py, data/port_analyst.py)

All Claude calls go through `data/llm.py`: model `ANTHROPIC_MODEL` (default `claude-sonnet-5-5`), effort `ANTHROPIC_EFFORT` (default `medium`), 90s timeout, no retries, server-side fallback beta. `complete_json` uses a JSON schema output format; `research_json` adds the web search tool (`AI_WEB_SEARCH=0` turns it off). Every caller has a deterministic path when the key is missing or the call fails. Claude output never feeds a category score.

Call types:
- `analyze_news_batch()`: severity + summary for headlines Claude has not judged yet (up to `NEWS_AI_MAX_ARTICLES` 35 per run), every `NEWS_AI_REFRESH_SECONDS` (6 h). Earlier severities are kept; a failure keeps the cached alerts flagged stale (up to 7 days). No key → headlines unscored
- `search_supply_chain_news()` (`data/web_news.py`): daily web search, up to `NEWS_WEB_SEARCH_MAX_USES` (8)
- `generate_briefing()`: daily 3-bullet briefing from the top `NEWS_BRIEFING_MAX_ALERTS` (15) merged alerts; also the on-demand helper in `api/briefing.py`
- `generate_full_report()`: daily Markdown report for `/report` (up to 50 articles). Skipped after a failed scoring call
- `generate_port_summaries()`: summary + `disruption_penalty` (0–50) for all 37 ports, from up to 100 RSS articles plus up to 25 web searches (`PORT_WEB_SEARCH_MAX_USES`). Map only
- `run_register_cycle()`: daily disruption register with web search (`REGISTER_WEB_SEARCH_MAX_USES` 8). Score = 100 − min(100, 0.3 × Σ(severity × trade share %)) over open events, stored as `geo_register`, weight `GEO_REGISTER_WEIGHT` = 0 (shadow) until Will turns it on. No key → the stored open events are rescored, never changed
- `generate_newsletter_stories()`: newsletter cron, up to 4 stories (headline, two-sentence summary) from RSS articles published since the last email, via `complete_json`. Claude names an article id; the link and source come from that article, never from Claude. The prompt keeps Claude off the index entirely (the news never feeds it), asks for one story per event, and, given `already_sent` (the stories of the last `NEWSLETTER_MEMORY_DAYS` days' emails), tells Claude not to repeat them unless an article reports a real new development; it may then return fewer than 4. Falls back to the feed's own titles

The daily score explanation (`generate_score_explanation`, `score_explanation`) was removed.

---

## Development Guidelines

### Adding a New Provider

1. Create `data/providers/my_provider.py` inheriting `BaseProvider`; put fetch/parse code for a new source in `data/sources/`
2. Set `category = "my_category"` matching a key in `CATEGORY_WEIGHTS` (or in a `SECTORS[...]["weights"]` for a sector category)
3. Implement `fetch_current()` → `tuple[float, dict]` with the required metadata keys (including `as_of`, `is_stale`, `inputs`), built from `InputReading`s and `blend_inputs`. Raise `RuntimeError` when every input is missing
4. Implement `fetch_history(days)` → real recomputed `pd.Series` dated by publication lag
5. Add anchors to `scripts/compute_anchors.py` and regenerate `data/score_anchors.json` (a versioned methodology change; `--sectors-only` adds sector keys and leaves every other value byte-identical)
6. Register in `data/aggregator.py`'s `_PROVIDERS` list
7. In `config.py`: weight in `CATEGORY_WEIGHTS` (or the sector's `weights`, keeping them equal and summing to 1.0), `FRESHNESS` per input, `CATEGORY_DROP_AFTER_DAYS`, `PUBLICATION_LAG_DAYS`, `CATEGORY_LABELS`, `CATEGORY_COLORS`, `INPUT_LABELS`
8. Update `/docs` (`api/docs.py` category card and summary row), README and this file; check the category table and readout render it

### Modifying the UI

- Layout structure: `components/layout.py`
- Panes: `components/terminal.py` builders; pure number logic goes in `components/terminal_data.py`
- Map: `components/charts.py` (`build_world_map`)
- Callbacks: `app.py` and `components/workspace_callbacks.py`. Use `ctx.triggered_id`, return `dash.no_update` for unchanged outputs
- Styling: `assets/terminal.css` tokens. Tier colors for the UI live in `terminal_data.TIER_COLORS`

### Editing Scores and Thresholds

All tunable values live in `config.py`; generated anchors live in `data/score_anchors.json`. Never put magic numbers in provider or component code. `/docs` reads weights, freshness limits and anchor values from config at request time; its `WORST_MONTHS` labels are checked against the anchors file by `tests/docs_page_test.py`.

---

## Deployment

### Render (primary)

- Deploy from `main` branch
- Build: `pip install -r requirements.txt` (includes `openpyxl`; `vaderSentiment` is gone)
- Start: `env -u GUNICORN_CMD_ARGS gunicorn app:server -c gunicorn.conf.py --access-logfile -` (clears Render's inherited `--preload`; see `docs/render-memory.md`)
- Python version from `.python-version` (3.13.1)
- Health check: `/health`
- Ephemeral filesystem — disk cache only survives within a session
- Newsletter: separate cron running `python scripts/send_newsletter.py` (needs the SMTP vars, `ADMIN_TOKEN`, `DATABASE_URL`, `NEWSLETTER_POSTAL_ADDRESS`)

### Boot Sequence on Render

1. Disk cache empty → load the database snapshot (at most about an hour old)
2. No database snapshot → load `fallback_snapshot_safe.json` if under 14 days old, else show the skeleton
3. Background thread fetches fresh data
4. Provisional panels refresh in place every 20s; the skeleton reloads the page once data is ready

---

## Things That Will Break If You're Not Careful

- **Local runs write production**: the local `.env` `DATABASE_URL` points at the production Neon database. `python app.py`, scripts, and tests that call `init_db()` or `record_daily_scores()` write real rows. `scripts/rebuild_category_history.py` loads `.env` itself, so even a bare script run (no `DATABASE_URL=` in front) targets production; every local command starts with `DATABASE_URL= GSC_DISABLE_BACKGROUND=1`, and leaving `DATABASE_URL=` out is how a command is pointed at production on purpose (the production rebuild in "History rebuild"). Always run with `DATABASE_URL=` (SQLite) and preview with `GSC_DISABLE_BACKGROUND=1` gunicorn.
- **Database calls on every cycle**: Neon suspends the compute after 5 idle minutes and bills it while it runs. One database call per 5-minute cycle keeps it running around the clock (about 180 CU-hours a month instead of about 17). Every runtime read or write must happen at most once per clock hour, in the first cycle of the hour: route reads through `aggregator._once_per_hour`. `test_second_cycle_in_an_hour_opens_no_database_connection` guards the aggregator. The long history read for `/history` follows the rule: it runs through `_once_per_hour` and only on the first load of each UTC day.
- **Multiple Gunicorn workers** — `_DATA_CACHE` is worker-local. Each worker fetches independently and serves inconsistent data. Always use 1 worker.
- **Blocking the main thread** — callbacks must read from cache only. Any API call in a callback will hang the page.
- **Weights not summing to 1.0** — engine raises `ValueError`; `config.py` raises at import for a bad sector. Renormalize explicitly on exclusion, never inside the engine.
- **Returning a neutral constant** — a provider with no usable input must raise `RuntimeError`. The old 50/85 fallbacks and `DEFAULT_FALLBACK_SCORES` are gone; don't bring them back.
- **Empty or reshaped 200 responses** — a renamed column, missing sheet or empty feature list must make the input missing, never score 0 or 100.
- **NY Fed file layout** — the GSCPI file changes its date formats without notice (December 2026: headers became `1/1/2022`, row labels `30-Nov-26`). An unknown format must fail the parse, never be guessed, and a file that downloads but cannot be read must raise, never be answered from the 60-day stale copy (that copy is for failed downloads only). In December 2026 the stale copy hid the new layout for about a week: the November reading went unread, a Render maintenance restart on Dec 12 emptied the disk cache, and from Dec 13 the category showed its stored fallback and the public history had blank days. When supply_chain is on a fallback, check the log for `GSCPI: skipping unparseable` and add the new format to `_VINTAGE_FORMATS` / `_ROW_DATE_FORMATS` with a test.
- **Newsletter repeats** — the daily email's candidates must stay inside the window since the last email and exclude every link in `newsletter_stories`. Do not widen `NEWSLETTER_FRESH_HOURS` toward the old 72 hours or drop the memory read; either brings back day-after repeats.
- **Monthly dates** — FRED dates months on the 1st. Measure age from `period_end()`, or August data looks a month older than it is.
- **Anchors are frozen** — don't rerun `compute_anchors.py` and commit casually; it changes every historical score. Re-anchoring is a deliberate, versioned methodology change.
- **Missing anchor** — `get_anchor()` must raise `RuntimeError("no anchor for <key>")` at fetch time, never `KeyError` at import.
- **Yahoo quotes** — live values only via `markets.scale_live` (or the guarded TTF path). A quote older than the official date or a ratio outside 0.5–2.0 must fall back to the official value.
- **Writing cache files directly** — bypasses atomic write protection. Use `data/cache.py` helpers.
- **Forgetting `aligned.iloc[-1] = current_score`** — sparklines will show yesterday's value as today. Always force the last point.
- **Not bumping cache key version** — old schema data will be deserialized into new code. Bump the version suffix when changing what's cached.
- **News in the score** — headlines are display only. Don't feed headline severity or sentiment into any category, and don't reintroduce VADER.
- **Register weight** — `GEO_REGISTER_WEIGHT` stays 0 until Will decides after the shadow comparison.
- **Provider return type** — must return `tuple[float, dict]`, not bare `float`. The aggregator handles both for legacy reasons but new providers should always use the tuple.
- **Never fabricate history** — `fetch_history()` must return only real measurements (stored daily scores or values recomputed from the actual source series). No proxy series level-shifted to match the current score, no backfilling leading NaNs with today's value. Short series render as gaps; that is correct.
- **Composite readers** — use `snapshot_composite(data)`; never recompute from `current_scores`, which lacks excluded categories.
- **Don't put WEI or BDRY back in the supply chain score** — WEI is a GDP-growth nowcast with no defensible sign (high growth coincided with the 2021 stress peak); BDRY double-counts the Baltic Dry Index inside GSCPI. Context only.
- **PortWatch credit** — "Sources: UN Global Platform; IMF PortWatch" must appear wherever its data does, and the API must stay free.
- **Sector isolation** — a sector category must never reach the composite, the global `disruptions`, the global degraded / fallback / stale / excluded lists, the top-level API `categories` or the `/health` status. Filter by `CATEGORY_WEIGHTS` when adding any global reader.
- **Bank of Japan terms** — keep the 24 h cache and the 6 h failure cache (no extra polling), keep `config.BOJ_CREDIT` verbatim on every BOJ-derived output, and get BOJ's permission before any commercial use (ads, paid API, paid tier). The memory and logic scores are not CC-BY-4.0 for commercial reuse.
- **History page data**: the page plots a day only when all eight global category rows exist for it, valued as the nominal-weight sum (as `terminal_data.index_history`). Never plot from `daily_scores` or from fewer than eight rows, never fill a gap, and never put sector data on it. Today's point is the snapshot composite only when no weighted category is excluded.
- **History page numbers**: every number on `/history` is computed at request time from the loaded history. Never type an index value into a template or config. `HISTORY_EPISODES` wording is Will's to approve; do not edit it casually.
- **Retired keys** — never reuse a `RETIRED_CATEGORIES` key; old `chip_*` / `aero_metals|orders|production|ppi` rows must never feed a sector tab.
- **Paid tests**: `RUN_LIVE_CLAUDE=1` makes billed Claude calls and writes the cache.
- **Large Postgres writes**: send them in paged statements (`psycopg2.extras.execute_batch`, as `database._upsert_dated` does), never `executemany` or one execute per row, because a long single transaction is closed by Neon and rolls back.

## Known Inconsistencies

- `_KEY_MIGRATIONS` in app.py still maps the legacy category name "ports" → "supply_chain". This should live in a migration module.
- `FRED_SCORE_LOOKBACK_DAYS` and the percentile helpers in `fred_client.py` (`normalize_series_inverse` / `_direct`) are no longer used by any provider; only `tests/fred_download_test.py` and the research script `aero/compute_proposed.py` call them.
- The Global CSV's profile column still reads "Baseline (Global)" so the Global export stayed byte-identical.
- `data/port_analyst.aggregate_disruption_score()` is no longer called (the port-disruption blend into geopolitical was removed); only a test uses it.
- `index_history` does not renormalize past days under an exclusion, so the sparkline's previous point can differ from "yesterday" in the readout on degraded days.
- A failed category's stored-score fallback age is measured from the date the score was stored, not from its data's as-of date.
- The St. Louis gauge threshold is statistical (10th percentile), not an official navigation stage, and the waterway record lows are not cut at 2025 like the other anchors.
- Known limitation, disclosed on /docs under "Limitations": the index measures supply-side stress and input costs. In a demand collapse, such as April 2020, oil and metal prices fall, so Energy and Input Costs read as healthy and offset the disruption elsewhere. The backtest reads April 2020 at about 70 (Stable) even though GSCPI (supply chain 30) and freight (51) were stressed. This is a deliberate property of averaging cost and disruption categories, disclosed rather than tuned away.
- `tests/check_fred_gpr.py` is a stale manual script, not a test.
