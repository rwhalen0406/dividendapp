# Dividend Investment Tracking App — Technical Specification & Implementation Plan

Status: Phase 0–1 scaffolded (see repo root). Sections below are the original design spec;
update them as implementation reveals corrections. The data source was originally
`stockanalysis.com` (HTML scraping) but switched to Yahoo Finance via the `yfinance` library
(§5) after the scraping approach proved too fragile to trust. Neither has been verified
against live data yet — the environment used to build this has no network access to either
site — see the module docstring in `yahoo_finance_client.py` for how to verify/fix it.

---

## 1. System Architecture

Single-user, local-first app. One Python process serves both the API and the server-rendered UI;
SQLite is the only datastore; the only outbound network calls are to Yahoo Finance (via `yfinance`).

```
┌─────────────────────────────────────────────────────────────────────────┐
│                          Browser (localhost)                            │
│  Jinja2-rendered pages + vanilla JS/fetch() for AJAX actions             │
│  Chart.js for price-history & projection charts (planned, not yet built) │
│                                                                           │
│  Pages: /            (dashboard)                                        │
│         /research/<ticker>                                              │
│         /history/<ticker>                                               │
│         /analysis                                                       │
│         /portfolio                                                      │
└───────────────┬─────────────────────────────────────┬───────────────────┘
                │ HTML (GET)                           │ JSON (fetch, AJAX)
                ▼                                       ▼
┌─────────────────────────────────────────────────────────────────────────┐
│                        Flask app  (app.py)                              │
│  Route handlers — thin: parse request → call module → render/return     │
├───────────────┬───────────────────┬───────────────────┬─────────────────┤
│  db.py         │  yahoo_finance_   │  analysis.py       │  sync.py        │
│  SQLite conn,  │  client.py        │  appreciation,     │  orchestrates   │
│  schema, CRUD  │  one yfinance     │  dividend growth,  │  "refresh all"  │
│                │  call -> price +  │  projections,      │  across every   │
│                │  dividend data    │  DRIP simulation   │  tracked ticker │
└───────┬────────┴─────────┬─────────┴─────────────────────┴───────┬───────┘
        │                  │ yfinance (curl_cffi under the hood)   │
        ▼                  ▼                                       │
┌──────────────────┐  ┌─────────────────────────────────┐          │
│  SQLite file      │  │  Yahoo Finance                   │◄─────────┘
│  data/dividend    │  │  Ticker.history() -- OHLCV +      │
│  app.db           │  │  Dividends column in one call    │
└──────────────────┘  └─────────────────────────────────┘
```

**Data flow, end to end (e.g. clicking "Refresh" on the dashboard):**

1. Browser → `POST /api/refresh_all`.
2. `app.py` calls `sync.refresh_all(conn)`.
3. `sync.py` reads every distinct ticker referenced by a `holdings` row, and for each calls
   `yahoo_finance_client.fetch_ticker_data(ticker)`, which:
   a. Fetches one `yf.Ticker(ticker).history(period="10y")` DataFrame — its OHLCV columns become
      `db.upsert_price_history(...)` rows, and its non-zero `Dividends` column entries become
      `db.upsert_dividend_payments(...)` rows.
   b. Derives yield/TTM-dividend/payout-frequency stats from that same data (see §5) and best-effort
      pulls fund name + payout ratio from `yf.Ticker().get_info()`, then `db.insert_dividend_research(...)`.
4. Each ticker's outcome (ok/error) is appended to a `refresh_log` row.
5. Response JSON summarizes: tickers refreshed, tickers failed (with reason), timestamp.
6. Browser updates the dashboard's "last refreshed" banner.

Analysis and portfolio-projection calculations are **never scraped live on request** — they always
read from the local SQLite cache (populated by the last refresh) so the Analysis and Portfolio pages
stay fast and don't hammer the external site on every keystroke/reload. If a ticker has no cached data
yet, the app fetches it once, synchronously, on first request (`sync.ensure_fresh`).

---

## 2. Database Schema (SQLite)

Plain `sqlite3` via `db.py` (no ORM), schema as a `CREATE TABLE IF NOT EXISTS` string run on startup,
one file at `data/dividendapp.db` (gitignored).

```sql
-- One row per ticker the app has ever pulled data for. Acts as the ticker registry
-- and holds the "latest snapshot" fields that don't need full history (current price,
-- payout frequency) so other tables can join on it cheaply.
CREATE TABLE IF NOT EXISTS tickers (
    ticker              TEXT PRIMARY KEY,          -- e.g. 'SCHD', normalized upper-case
    name                TEXT,                      -- fund/company name, from research page
    last_price          REAL,                      -- most recent close from price_history
    last_price_date     TEXT,                      -- ISO date of last_price
    payout_frequency    TEXT,                      -- 'monthly' | 'quarterly' | 'semi-annual' | 'annual'
    created_at          TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at          TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Snapshot of the /dividend/ page, one row per successful pull (append-only history of
-- the summary stats, not just "latest"), so trend-of-trend questions are possible later.
CREATE TABLE IF NOT EXISTS dividend_research (
    id                    INTEGER PRIMARY KEY AUTOINCREMENT,
    ticker                TEXT NOT NULL REFERENCES tickers(ticker),
    pulled_at             TEXT NOT NULL DEFAULT (datetime('now')),
    dividend_yield_pct    REAL,
    annual_dividend       REAL,
    payout_frequency      TEXT,
    ex_dividend_date      TEXT,
    declaration_date      TEXT,
    record_date           TEXT,
    payment_date          TEXT,
    dividend_growth_1y_pct  REAL,
    dividend_growth_3y_pct  REAL,
    dividend_growth_5y_pct  REAL,
    payout_ratio_pct      REAL,
    source_url            TEXT NOT NULL,
    raw_json              TEXT
);
CREATE INDEX IF NOT EXISTS idx_dividend_research_ticker_time
    ON dividend_research(ticker, pulled_at DESC);

-- Per-payout dividend history rows, parsed from the table on the /dividend/ page.
CREATE TABLE IF NOT EXISTS dividend_payments (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    ticker            TEXT NOT NULL REFERENCES tickers(ticker),
    ex_dividend_date  TEXT NOT NULL,
    cash_amount       REAL NOT NULL,
    declaration_date  TEXT,
    record_date       TEXT,
    payment_date      TEXT,
    pulled_at         TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE(ticker, ex_dividend_date)
);
CREATE INDEX IF NOT EXISTS idx_dividend_payments_ticker_date
    ON dividend_payments(ticker, ex_dividend_date);

-- Daily OHLCV rows parsed from the /history/ page.
CREATE TABLE IF NOT EXISTS price_history (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ticker      TEXT NOT NULL REFERENCES tickers(ticker),
    date        TEXT NOT NULL,        -- ISO 'YYYY-MM-DD'
    open        REAL,
    high        REAL,
    low         REAL,
    close       REAL NOT NULL,
    volume      INTEGER,
    pulled_at   TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE(ticker, date)
);
CREATE INDEX IF NOT EXISTS idx_price_history_ticker_date
    ON price_history(ticker, date);

-- User-defined brokerage/retirement accounts.
CREATE TABLE IF NOT EXISTS accounts (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL,
    created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

-- A position: one ticker within one account.
CREATE TABLE IF NOT EXISTS holdings (
    id                    INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id            INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    ticker                TEXT NOT NULL REFERENCES tickers(ticker),
    shares                REAL NOT NULL DEFAULT 0,      -- fractional shares supported
    dividend_reinvest     INTEGER NOT NULL DEFAULT 1,   -- 0/1 boolean (DRIP on/off)
    continue_buying       INTEGER NOT NULL DEFAULT 0,   -- 0/1 boolean
    monthly_buy_amount    REAL NOT NULL DEFAULT 0,      -- $ added per month if continue_buying
    created_at            TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at            TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE(account_id, ticker)
);

-- Audit trail for the "Refresh" action, surfaced in the UI as "last refreshed" and
-- used to decide whether a ticker's data is stale.
CREATE TABLE IF NOT EXISTS refresh_log (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    ticker        TEXT,                 -- NULL for a whole-app "refresh all" summary row
    kind          TEXT NOT NULL,        -- 'refresh' (one ticker) | 'refresh_all'
    status        TEXT NOT NULL,        -- 'ok' | 'error'
    error_message TEXT,
    started_at    TEXT NOT NULL,
    finished_at   TEXT NOT NULL
);
```

Notes:
- `dividend_research` is append-only (small row count — one pull per ticker per refresh) so
  historical yield/growth trends are queryable later without a migration. `tickers.payout_frequency`/
  `last_price` are the denormalized "current" view everything else joins on.
- `price_history` and `dividend_payments` use `UNIQUE` constraints so refresh is a plain
  `INSERT ... ON CONFLICT DO UPDATE` (idempotent upsert), never duplicate rows on re-pull.
- No `analysis_results`/`projection` table — those are pure functions of cached data, computed
  on request in `analysis.py`.

---

## 3. API Endpoint Specification

### Pages (HTML)

| Method | Path | Purpose |
|---|---|---|
| GET | `/` | Dashboard: accounts summary, total portfolio value, "Refresh" button, last-refresh timestamp |
| GET | `/research/<ticker>` | Research page for one ticker (Feature 1) |
| GET | `/history/<ticker>` | Price history page for one ticker (Feature 2) |
| GET | `/analysis` | Analysis form + results (Feature 3) |
| GET | `/portfolio` | Accounts & holdings management (Feature 4) |

### Research & History data (Features 1, 2, 5)

| Method | Path | Body / Query | Response |
|---|---|---|---|
| GET | `/api/research/<ticker>` | — | Latest cached `dividend_research` row + `dividend_payments` list. `404` if never pulled. |
| POST | `/api/research/<ticker>/refresh` | — | Runs a full Yahoo Finance refresh for this ticker now (same call as History's refresh — one `yfinance` pull covers both), returns fresh JSON. `502` on fetch failure. |
| GET | `/api/history/<ticker>?range=1y` | `range`: `1m,6m,ytd,1y,5y,max` (default `5y`) | Cached `price_history` rows in range, ascending by date. |
| POST | `/api/history/<ticker>/refresh` | — | Same combined refresh as above, for callers that only care about price history. |
| POST | `/api/refresh_all` | — | Runs `sync.refresh_all()` across every ticker referenced by any holding. Backs the Feature 5 "Refresh" button. |

Staleness rule: `/research/<ticker>` and `/history/<ticker>` auto-refresh only if there's no cached
data at all, or the most recent row is older than `STALE_AFTER_HOURS` (default 24h) — otherwise they
serve cached data instantly.

### Analysis (Feature 3)

`POST /api/analysis` — body `{ "ticker": "SCHD", "amount": 10000 }` — see `analysis.analyze_ticker()`
for the exact response shape (current price, shares purchased, avg appreciation/dividend, and a
projections array for 5/10/15/20 years).

### Portfolio (Feature 4)

Standard CRUD for `/api/accounts`, `/api/accounts/<id>/holdings`, `/api/holdings/<id>`, plus
`POST /api/portfolio/project` (body `{ "as_of_date": "YYYY-MM-DD" }`) which runs the DRIP simulation
(`analysis.project_portfolio()`) across every holding and returns per-holding + aggregate projections.

All `POST/PUT` bodies are JSON; validation errors return `400` with `{"error": "..."}`.

---

## 4. Frontend Page Structure

Server-rendered Jinja2 (`templates/`) + `static/app.js` (fetch-based AJAX) + `static/style.css`.
Charts are a small hand-rolled inline-SVG line renderer (`renderLineChart()` in `static/app.js`), not
Chart.js — the build environment has no path to any CDN to vendor a library from, and a dependency-free
renderer covering exactly what this app needs (single-series line charts with gridlines/tooltips) avoids
that problem entirely while keeping the "no CDN, no build step" constraint from §7. `/history/<ticker>`
still renders its series as a plain table (not yet switched over); `/analysis` (projected value) and
`/portfolio` (per-holding value + share-count growth, after clicking Project) use `renderLineChart()`.

1. **Dashboard (`/`)** — refresh button, per-account summary cards, aggregate portfolio value.
2. **Research page (`/research/<ticker>`)** — summary stat grid, dividend payment history table,
   per-ticker refresh.
3. **History page (`/history/<ticker>`)** — range selector, OHLCV data table (chart planned).
4. **Analysis page (`/analysis`)** — ticker + amount form, stat row, 5/10/15/20yr projection table.
5. **Portfolio page (`/portfolio`)** — accounts, holdings table with DRIP/continue-buying toggles,
   add account/holding forms, date-picker-driven projection across the same table.

---

## 5. Data Source: Yahoo Finance via `yfinance`

**Originally this app scraped `stockanalysis.com`'s HTML pages directly.** That approach was dropped —
the site has no public API, so it meant guessing table columns and summary-stat label text with no way
to verify against the live DOM from the build environment, which is exactly the kind of fragility a
"light backend" shouldn't depend on. It's replaced with `yahoo_finance_client.py`, built on the
`yfinance` library (pinned to `1.5.2` in `requirements.txt`).

**Why `yfinance` instead of hand-rolling requests to Yahoo's endpoints directly:** Yahoo's chart API
requires a session cookie + "crumb" token and TLS fingerprint that a plain `requests` call doesn't
produce; `yfinance` 1.x handles this internally via `curl_cffi` (browser TLS impersonation) rather than
plain `requests`. This was confirmed by inspecting the installed library's source — `Ticker.history()`
and `Ticker.get_info()` route through `yfinance/data.py`'s cookie/crumb handling, not a bare HTTP GET.
Re-implementing that by hand would be reinventing a maintenance burden `yfinance` already carries.

**What one call gives us:** `yf.Ticker(ticker).history(period="10y", interval="1d", auto_adjust=False)`
returns a single DataFrame indexed by date with `Open/High/Low/Close/Volume` **and** a `Dividends`
column (non-zero on ex-dividend dates) and a `Stock Splits` column — confirmed against the installed
library's actual signature (`yfinance/scrapers/history.py`), not assumed. This single call covers both
"price history" (Feature 2) and "dividend payment history" (part of Feature 1) — no separate page/table
to parse, no column-name guessing.

**What still needs live verification:** the environment used to build this has no network path to
Yahoo Finance either (confirmed via a separate reconnaissance session in a "trusted network" environment
that hit the same block), so the actual returned data shape has not been inspected — only the library's
source code and function signatures were. Two things in particular to sanity-check on a real ticker:

1. **`payout_frequency` inference** (`_infer_payout_frequency` in `yahoo_finance_client.py`): computed
   from the median gap between the last ~9 ex-dividend dates (≤45 days → monthly, ≤135 → quarterly,
   ≤270 → semi-annual, else annual). This is a heuristic, not data Yahoo provides directly — check it
   against a real monthly-payer (e.g. a covered-call ETF) and a real quarterly-payer.
2. **`yf.Ticker().get_info()`** — used only for the fund's display name and (best-effort) payout ratio,
   deliberately kept off the critical path since it's a separate, slower, historically flaky endpoint.
   If it fails or returns partial data, refresh still succeeds using only `.history()` data; `name` and
   `payout_ratio_pct` just stay `None`.

**Diagnosing a bad-looking result:** every refresh saves what was actually returned to
`data/debug_data/<TICKER>_history.csv` (the full history DataFrame) and
`data/debug_data/<TICKER>_info.json` (the best-effort info dict), overwritten each pull, gitignored —
see `_save_debug_data` in `yahoo_finance_client.py`. Check those files against what the app displays
before assuming a bug in the calculation layer (`analysis.py`) rather than the data layer.

**Politeness & reliability:** cache aggressively (§3 staleness rule — never refetch more than once per
explicit refresh or once per `STALE_AFTER_HOURS`), rate-limited (`REFRESH_ALL_DELAY_SECONDS`) sequential
requests in `sync.refresh_all()`, retry-with-backoff on transient failures in `_history_with_retry`.

---

## 6. Calculation Formulas

Implemented in `analysis.py`, pure functions over cached SQLite data — no network calls in that module.

### 6.1 Average stock appreciation (%) — `compute_appreciation_rate`

CAGR over the available cached history, capped to a 5-year lookback window if more data exists:

```
years = (last_date - first_date).days / 365.25
appreciation_rate = (last_close / first_close) ** (1 / years) - 1
```

### 6.2 Average dividend payout ($ and %) — `compute_dividend_growth_rate`, `ttm_dividend`

```
ttm_dividend = sum(cash_amount for payments in the trailing 12 months)
avg_dividend_pct = ttm_dividend / current_price * 100
dividend_growth_rate = CAGR of summed-per-calendar-year dividend totals
                        (partial first/last years excluded via a modal-payment-count filter)
```

### 6.3 Stock Analysis page projections (Feature 3) — `analyze_ticker`

Static buy-and-hold — share count is fixed at `investment_amount / current_price` for every horizon
(no reinvestment modeled here; that's Portfolio's job):

```
projected_price[N]                = current_price * (1 + appreciation_rate) ** N
projected_annual_div_per_share[N] = current_annual_dividend_per_share * (1 + dividend_growth_rate) ** N
projected_monthly_dividend[N]     = shares_purchased * projected_annual_div_per_share[N] / 12
```

### 6.4 Portfolio reinvestment (DRIP) simulation (Feature 4) — `project_holding`

Monthly time-stepped simulation (simpler to implement/test than a closed form once quarterly-vs-monthly
payout frequency and optional monthly contributions are both in play):

```
for each month from today to as_of_date:
    price *= (1 + monthly_price_growth)
    if this month is a payout month for the ticker's frequency:
        div_per_share *= (1 + monthly_div_growth) ** months_since_last_payout
        dividend_cash = shares * div_per_share
        if dividend_reinvest: shares += dividend_cash / price
        else: cash_dividends_received += dividend_cash
    if continue_buying: shares += monthly_buy_amount / price
```

At the target date: `projected_value = shares * price`,
`projected_annual_dividend_income = shares * div_per_share * payouts_per_year`.

---

## 7. Technology Stack

| Layer | Choice |
|---|---|
| Backend framework | Flask |
| Market data | `yfinance` (wraps Yahoo Finance's internal API; handles session/crumb/TLS-fingerprint requirements internally via `curl_cffi`) |
| Calculations | Plain Python (no numpy dependency needed in practice; kept in requirements.txt for future use) |
| Database | SQLite via the `sqlite3` stdlib module, no ORM |
| Frontend | Jinja2 server-rendered templates + vanilla JS (`fetch`), no build step |
| Charts | Hand-rolled inline-SVG line chart (`renderLineChart()` in `static/app.js`) — no library/CDN |
| Config/secrets | `python-dotenv` + `config.py`, `.env` gitignored |

---

## 8. Implementation Status & Remaining Work

**Done (this scaffold):**
- Repo structure, `config.py`, `db.py` (full schema), `requirements.txt`, `.env.example`, `.gitignore`.
- `yahoo_finance_client.py`: single-call fetch (price + dividend history from one `yfinance` DataFrame,
  best-effort name/payout-ratio from `.get_info()`), payout-frequency inference, debug-data capture.
  Verified against the installed library's actual source (signatures, cookie/crumb handling) but not
  yet against live Yahoo Finance data — no network path to it from the build environment (see §5).
- `analysis.py`: CAGR, dividend growth, Feature 3 projections, Feature 4 DRIP simulation — verified
  against synthetic seeded data (7% price CAGR, 5% dividend growth both computed correctly) and against
  a mocked `yahoo_finance_client` fetch exercising the full parse path.
- `sync.py`: `refresh_all()` / `refresh_ticker()` (now a single combined fetch+store per ticker,
  simplified from the old two-call research/history split) / `ensure_fresh()`, with rate limiting and
  error isolation (one bad ticker doesn't abort the batch).
- `app.py`: all routes from §3, backed by minimal-but-functional Jinja2 templates for all 5 pages.
- "Show your work" transparency: `analyze_ticker()` returns a `methodology` block (the actual
  first/last price+date the appreciation CAGR came from, the dividend-growth CAGR derivation, and a
  per-horizon formula string with real numbers substituted in); the Analysis page renders these plus a
  projected-value growth chart. The DRIP simulation (`_simulate_holding()`/`project_holding()`) returns
  an `assumptions` block (rates used, payout frequency, months simulated, reinvest/buying flags) and a
  yearly `series` of {date, shares, value}; the Portfolio page renders assumptions text plus per-holding
  value and share-count growth charts after clicking Project.
- Smoke-tested end-to-end: app boots, all pages return 200, account/holding CRUD works, analysis and
  portfolio projection endpoints degrade gracefully (502 with a clear error) when a ticker has no
  cached data instead of crashing. New methodology/series/assumptions fields verified against a mocked
  `yahoo_finance_client` fetch (correct CAGR, correct formula strings, monotonically increasing
  shares/value series through a full app request, not just the calculation layer in isolation).

**Remaining:**
1. **Verify against live Yahoo Finance data** (§5) — this is the critical path; run the app (or
   `python -m yahoo_finance_client SCHD`) from a machine with real network access, check
   `data/debug_data/` against what's displayed, and fix `_infer_payout_frequency` or the stats
   derivation in `yahoo_finance_client.py` if anything's off.
2. **`/history/<ticker>` still renders as a plain table** — swap in `renderLineChart()` (already used
   on Analysis/Portfolio) for the price series.
3. **Polish** — empty/error states, refresh staleness indicators surfaced more visibly in the UI,
   a simple refresh-log/diagnostics view.
4. **Security pass before any non-local exposure** — bind to `127.0.0.1` by default (already the
   config default), Flask debug off in production, `pip-audit` before release.
