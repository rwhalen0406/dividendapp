# Dividend Tracker

A small local-first Flask app for tracking dividend-paying stocks/ETFs: pulls price and dividend
history from Yahoo Finance (via the `yfinance` library), lets you model projected returns for a
hypothetical investment, and tracks a real portfolio across accounts with dividend-reinvestment (DRIP)
modeling.

See `docs/architecture-spec.md` for the full design spec (schema, API, formulas, phased plan) and
`docs/architecture-spec.md#8-implementation-status--remaining-work` for what's built vs. still needed.

## ⚠️ Data source note

This app previously scraped `stockanalysis.com`'s HTML pages directly, which turned out to be fragile
(no API, page structure had to be guessed, easy to break on a redesign). It now pulls data through
`yfinance`, a widely-used library that wraps Yahoo Finance's internal JSON API and handles Yahoo's
session/anti-bot requirements itself -- structured data, not table scraping. This has **not been
verified against live Yahoo Finance data** either (the environment used to build this had no network
access to Yahoo Finance to test against) -- if numbers still look wrong after pulling this change, see
the "If numbers look wrong" section below.

## Setup

1. **Install dependencies:**
   ```bash
   python3 -m venv venv
   ./venv/bin/pip install -r requirements.txt
   ```

2. **(Optional) configure environment variables:**
   ```bash
   cp .env.example .env
   # edit .env if you want to change the port, staleness window, etc. -- defaults work fine.
   ```

3. **Run the app:**
   ```bash
   ./venv/bin/python app.py
   ```
   Then open http://127.0.0.1:8080

4. Go to **Portfolio**, add an account, then add a holding by ticker -- this triggers a first-time
   data pull for that ticker. Use the **Refresh** button on the dashboard any time to re-pull price and
   dividend data for every tracked ticker (Feature 5).

## What it does

- **Research** (`/research/<ticker>`): dividend yield, annual dividend (trailing 12mo), payout
  frequency (inferred from payment cadence), ex-dividend date, payout ratio (best-effort), and full
  dividend payment history -- all derived from Yahoo Finance data via `yahoo_finance_client.py`.
- **History** (`/history/<ticker>`): daily OHLCV price history from the same Yahoo Finance pull.
- **Analysis** (`/analysis`): enter a ticker + dollar amount, see current price, shares purchased,
  historical average appreciation/dividend, and projected price + monthly dividend at 5/10/15/20 years
  (static buy-and-hold, no reinvestment).
- **Portfolio** (`/portfolio`): track holdings across multiple accounts, toggle dividend reinvestment
  and "keep buying" per holding, and project share count/value/dividend income to any future date via
  a monthly-stepped DRIP simulation.

## If numbers look wrong

Every refresh (button in the app, `/api/*/refresh`, or first-time-adding-a-holding) saves what
`yfinance` actually returned to `data/debug_data/<TICKER>_history.csv` (the full price + dividend
DataFrame) and `data/debug_data/<TICKER>_info.json` (best-effort fund/company info), overwritten each
pull, gitignored. Just use the app normally, then open those files (or share them) to see exactly what
was fetched vs. what got parsed into the Research/Analysis/Portfolio pages. `payout_frequency` is
inferred from the median gap between recent ex-dividend dates (see `_infer_payout_frequency` in
`yahoo_finance_client.py`) -- if a fund's actual schedule is irregular, that heuristic is the first
place to check.

## Data & storage

Everything is cached locally in `data/dividendapp.db` (SQLite, gitignored). The app never re-fetches on
every page load -- cached data is served instantly and only refreshed when explicitly requested or
when it's older than `STALE_AFTER_HOURS` (default 24h, see `.env.example`).

## Security posture

- No login -- this is meant to run on `127.0.0.1` only (the default). Don't set `HOST=0.0.0.0` unless
  you intend to expose it beyond your own machine, and put real auth in front of it if you do.
- Flask debug mode stays off by default (`FLASK_DEBUG=false`).
- No API keys or secrets needed -- Yahoo Finance access via `yfinance` requires no credentials.
- Run `./venv/bin/pip install pip-audit && ./venv/bin/pip-audit -r requirements.txt` periodically.

## Tech stack

Python 3 / Flask, `yfinance` for market data, `pandas` for the underlying data handling, SQLite (stdlib
`sqlite3`) as the only datastore, server-rendered Jinja2 templates with vanilla JS -- no frontend build
step.
