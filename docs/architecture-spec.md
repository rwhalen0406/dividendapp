# Dividend Investment Tracking App — Technical Specification & Implementation Plan

Status: Phase 0–1 scaffolded (see repo root). Sections below are the original design spec;
update them as implementation reveals corrections (especially §5 — the scraper was written
without live access to `stockanalysis.com` and needs verification, see the module docstring
in `stockanalysis_client.py`).

---

## 1. System Architecture

Single-user, local-first app. One Python process serves both the API and the server-rendered UI;
SQLite is the only datastore; the only outbound network calls are to `stockanalysis.com`.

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
│  db.py         │  stockanalysis_   │  analysis.py       │  sync.py        │
│  SQLite conn,  │  client.py        │  appreciation,     │  orchestrates   │
│  schema, CRUD  │  fetch + parse    │  dividend growth,  │  "refresh all"  │
│                │  dividend/history │  projections,      │  across every   │
│                │  pages            │  DRIP simulation   │  tracked ticker │
└───────┬────────┴─────────┬─────────┴─────────────────────┴───────┬───────┘
        │                  │ requests.get()                        │
        ▼                  ▼                                       │
┌──────────────────┐  ┌─────────────────────────────────┐          │
│  SQLite file      │  │  stockanalysis.com               │◄─────────┘
│  data/dividend    │  │  /etf/{ticker}/dividend/         │
│  app.db           │  │  /etf/{ticker}/history/          │
└──────────────────┘  └─────────────────────────────────┘
```

**Data flow, end to end (e.g. clicking "Refresh" on the dashboard):**

1. Browser → `POST /api/refresh_all`.
2. `app.py` calls `sync.refresh_all(conn)`.
3. `sync.py` reads every distinct ticker referenced by a `holdings` row, and for each:
   a. `stockanalysis_client.fetch_dividend_page(ticker)` → parsed dict → `db.insert_dividend_research(...)`.
   b. `stockanalysis_client.fetch_history_page(ticker)` → list of daily rows → `db.upsert_price_history(...)`.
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
    kind          TEXT NOT NULL,        -- 'research' | 'history' | 'refresh_all'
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
| POST | `/api/research/<ticker>/refresh` | — | Fetches `/etf/<ticker>/dividend/` now, upserts, returns fresh JSON. `502` on scrape/parse failure. |
| GET | `/api/history/<ticker>?range=1y` | `range`: `1m,6m,ytd,1y,5y,max` (default `5y`) | Cached `price_history` rows in range, ascending by date. |
| POST | `/api/history/<ticker>/refresh` | — | Fetches `/etf/<ticker>/history/` now, upserts rows. |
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
Chart.js is planned for price-history/projection charts but not yet vendored/wired in — both
`/history/<ticker>` and `/analysis` currently render their series as plain tables; swap in Chart.js
as a drop-in enhancement once vendored locally (see §7 — deliberately no CDN dependency).

1. **Dashboard (`/`)** — refresh button, per-account summary cards, aggregate portfolio value.
2. **Research page (`/research/<ticker>`)** — summary stat grid, dividend payment history table,
   per-ticker refresh.
3. **History page (`/history/<ticker>`)** — range selector, OHLCV data table (chart planned).
4. **Analysis page (`/analysis`)** — ticker + amount form, stat row, 5/10/15/20yr projection table.
5. **Portfolio page (`/portfolio`)** — accounts, holdings table with DRIP/continue-buying toggles,
   add account/holding forms, date-picker-driven projection across the same table.

---

## 5. Data Parsing & Scraping Strategy for stockanalysis.com

**This section needs live verification before being trusted.** It was written (and the scraper in
`stockanalysis_client.py` implemented) without live access to `stockanalysis.com` — the environment
that authored this code had that domain blocked at the network layer. `stockanalysis_client.py`'s
module docstring has the concrete steps to verify/fix it; summary:

1. **Check for a hidden JSON hydration source first.** stockanalysis.com is a Next.js site; view-source
   or the Network tab may reveal an embedded `__NEXT_DATA__` blob or an internal `/api/...` JSON route
   the page calls client-side. If either exists, prefer it over HTML scraping — far more stable across
   redesigns than CSS-selector/table scraping.
2. **Fallback (what's currently implemented): resilient HTML scraping.**
   - `requests` with an honest `User-Agent` (`config.SCRAPER_USER_AGENT`), retry-with-backoff on
     `429`/`5xx`, hard-fail with a clear message on `403`.
   - `pandas.read_html` for `<table>` elements (dividend payment history, price history).
   - Summary stat tiles (yield, payout frequency, etc.) extracted via a label/value line-pairing scan
     over the page's visible text (`_extract_label_value_pairs` in `stockanalysis_client.py`) — this
     avoids depending on CSS classes/IDs that a redesign would break, at the cost of being somewhat
     fragile to *label wording* changes instead.
3. **Politeness & reliability:**
   - Cache aggressively (§3 staleness rule) — never refetch more than once per explicit refresh or once
     per `STALE_AFTER_HOURS`.
   - Rate-limited (`REFRESH_ALL_DELAY_SECONDS`) sequential requests in `sync.refresh_all()`.
   - Check `https://stockanalysis.com/robots.txt` and terms of service before scraping in earnest — if
     disallowed, evaluate the paid stockanalysis.com API product instead.

**Before trusting real numbers from this app:** run `python -m stockanalysis_client SCHD` from a
machine that can reach the site, compare the output to what the page actually shows, and fix
`_STAT_LABELS`/table column mapping in `stockanalysis_client.py` as needed. Save the fetched HTML into
`tests/fixtures/` and pin a regression test so a future site redesign fails a test instead of silently
returning wrong numbers.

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
| HTTP client (scraping) | `requests`, with retry/backoff |
| HTML parsing | `pandas.read_html` + BeautifulSoup4 fallback |
| Calculations | Plain Python (no numpy dependency needed in practice; kept in requirements.txt for future use) |
| Database | SQLite via the `sqlite3` stdlib module, no ORM |
| Frontend | Jinja2 server-rendered templates + vanilla JS (`fetch`), no build step |
| Charts | Chart.js, vendored locally when added (no CDN) — not yet wired in |
| Config/secrets | `python-dotenv` + `config.py`, `.env` gitignored |

---

## 8. Implementation Status & Remaining Work

**Done (this scaffold):**
- Repo structure, `config.py`, `db.py` (full schema), `requirements.txt`, `.env.example`, `.gitignore`.
- `stockanalysis_client.py`: fetch + parse functions (needs live-site verification, see §5).
- `analysis.py`: CAGR, dividend growth, Feature 3 projections, Feature 4 DRIP simulation — verified
  against synthetic seeded data (7% price CAGR, 5% dividend growth both computed correctly).
- `sync.py`: `refresh_all()` / `refresh_ticker()` / `ensure_fresh()` with rate limiting and error
  isolation (one bad ticker doesn't abort the batch).
- `app.py`: all routes from §3, backed by minimal-but-functional Jinja2 templates for all 5 pages.
- Smoke-tested end-to-end: app boots, all pages return 200, account/holding CRUD works, analysis and
  portfolio projection endpoints degrade gracefully (502 with a clear error) when a ticker has no
  cached data instead of crashing.

**Remaining:**
1. **Verify the scraper against the live site** (§5) — this is the critical path; nothing else matters
   if `stockanalysis_client.py` can't actually pull real data. Run it from a machine that can reach
   `stockanalysis.com`, fix field mappings, add fixture-based regression tests.
2. **Chart.js** — vendor locally, wire into `/history/<ticker>` and `/analysis`.
3. **Polish** — empty/error states, refresh staleness indicators surfaced more visibly in the UI,
   a simple refresh-log/diagnostics view.
4. **Security pass before any non-local exposure** — bind to `127.0.0.1` by default (already the
   config default), Flask debug off in production, `pip-audit` before release.
