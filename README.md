# Dividend Tracker

A small local-first Flask app for tracking dividend-paying stocks/ETFs: pulls research and price
history from [stockanalysis.com](https://stockanalysis.com), lets you model projected returns for a
hypothetical investment, and tracks a real portfolio across accounts with dividend-reinvestment (DRIP)
modeling.

See `docs/architecture-spec.md` for the full design spec (schema, API, formulas, phased plan) and
`docs/architecture-spec.md#8-implementation-status--remaining-work` for what's built vs. still needed.

## ⚠️ Before you rely on this for real numbers

The `stockanalysis.com` scraper (`stockanalysis_client.py`) was written without live access to the
site and **has not been verified against the real page structure**. If Analysis/Research/History
numbers look wrong: every refresh (button in the app, or `/api/*/refresh`, or first-time-adding-a-
holding) saves the raw HTML it actually received to `data/debug_html/<TICKER>_dividend.html` and
`data/debug_html/<TICKER>_history.html` (overwritten each pull, gitignored). Just use the app
normally, then open those two files (or share them) to see exactly what the scraper saw vs. what it
parsed out of it. See the module docstring in `stockanalysis_client.py` for how to fix the parser once
you know what's wrong (and check `robots.txt`/terms of service before scraping in earnest).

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
   data pull for that ticker. Use the **Refresh** button on the dashboard any time to re-pull research
   and price history for every tracked ticker (Feature 5).

## What it does

- **Research** (`/research/<ticker>`): dividend yield, annual dividend, payout frequency, ex-dividend
  date, growth, and full payment history, pulled from `stockanalysis.com/etf/<ticker>/dividend/`.
- **History** (`/history/<ticker>`): daily OHLCV price history, pulled from
  `stockanalysis.com/etf/<ticker>/history/`.
- **Analysis** (`/analysis`): enter a ticker + dollar amount, see current price, shares purchased,
  historical average appreciation/dividend, and projected price + monthly dividend at 5/10/15/20 years
  (static buy-and-hold, no reinvestment).
- **Portfolio** (`/portfolio`): track holdings across multiple accounts, toggle dividend reinvestment
  and "keep buying" per holding, and project share count/value/dividend income to any future date via
  a monthly-stepped DRIP simulation.

## Data & storage

Everything is cached locally in `data/dividendapp.db` (SQLite, gitignored). The app never re-scrapes on
every page load -- cached data is served instantly and only refreshed when explicitly requested or
when it's older than `STALE_AFTER_HOURS` (default 24h, see `.env.example`).

## Security posture

- No login -- this is meant to run on `127.0.0.1` only (the default). Don't set `HOST=0.0.0.0` unless
  you intend to expose it beyond your own machine, and put real auth in front of it if you do.
- Flask debug mode stays off by default (`FLASK_DEBUG=false`).
- No API keys or secrets needed -- stockanalysis.com scraping requires no credentials.
- Run `./venv/bin/pip install pip-audit && ./venv/bin/pip-audit -r requirements.txt` periodically.

## Tech stack

Python 3 / Flask, `requests` + `pandas`/BeautifulSoup4 for scraping and parsing, SQLite (stdlib
`sqlite3`) as the only datastore, server-rendered Jinja2 templates with vanilla JS -- no frontend build
step.
