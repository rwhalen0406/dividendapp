"""Orchestrates pulling fresh price/dividend data for tracked tickers."""
import time
from datetime import datetime, timedelta

import config
import db
import yahoo_finance_client as yf_client


def refresh_ticker(conn, ticker):
    """Pulls price history + dividend data for one ticker from Yahoo Finance (both come
    back from a single yfinance call). Returns (ok: bool, error: str | None). Never
    raises -- failures are logged and reported back to the caller so refresh_all() can
    keep going with other tickers."""
    ticker = ticker.upper()
    db.upsert_ticker(conn, ticker)
    started = datetime.utcnow().isoformat()
    try:
        result = yf_client.fetch_ticker_data(ticker)
        db.upsert_price_history(conn, ticker, result["price_history"])
        db.upsert_dividend_payments(conn, ticker, result["dividend_payments"])
        db.insert_dividend_research(conn, ticker, result["stats"], source_url=yf_client.profile_url(ticker))
        db.upsert_ticker(
            conn, ticker, name=result.get("name"), payout_frequency=result["stats"].get("payout_frequency")
        )
        db.log_refresh(conn, ticker, "refresh", "ok", None, started, datetime.utcnow().isoformat())
        return True, None
    except Exception as exc:  # noqa: BLE001 -- must not abort refresh_all() for one bad ticker
        error = str(exc)
        db.log_refresh(conn, ticker, "refresh", "error", error, started, datetime.utcnow().isoformat())
        return False, error


def refresh_all(conn, tickers=None):
    """Refreshes every ticker referenced by a holding (Feature 5), or an explicit
    ticker list. Rate-limited between tickers to be polite to Yahoo Finance."""
    tickers = tickers or db.list_holding_tickers(conn)
    started_at = datetime.utcnow().isoformat()
    refreshed, failed = [], []

    for i, ticker in enumerate(tickers):
        if i > 0:
            time.sleep(config.REFRESH_ALL_DELAY_SECONDS)
        ok, error = refresh_ticker(conn, ticker)
        (refreshed if ok else failed).append(
            {"ticker": ticker} if ok else {"ticker": ticker, "error": error}
        )

    finished_at = datetime.utcnow().isoformat()
    db.log_refresh(
        conn, None, "refresh_all",
        "ok" if not failed else "error",
        f"{len(failed)} ticker(s) failed" if failed else None,
        started_at, finished_at,
    )
    return {
        "refreshed": [r["ticker"] for r in refreshed],
        "failed": failed,
        "started_at": started_at,
        "finished_at": finished_at,
    }


def is_stale(latest_pulled_at):
    if not latest_pulled_at:
        return True
    pulled = datetime.fromisoformat(latest_pulled_at)
    return datetime.utcnow() - pulled > timedelta(hours=config.STALE_AFTER_HOURS)


def ensure_fresh(conn, ticker):
    """Used by page/API handlers: fetches a ticker on first-ever view or once its
    cached data has gone stale (see architecture-spec.md section 3 staleness rule)."""
    research = db.get_latest_dividend_research(conn, ticker)
    history = db.get_price_history(conn, ticker)
    if research is None or is_stale(research.get("pulled_at")) or not history:
        refresh_ticker(conn, ticker)
