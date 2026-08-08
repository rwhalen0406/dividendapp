"""Orchestrates pulling fresh research + history data for tracked tickers."""
import time
from datetime import datetime, timedelta

import config
import db
import stockanalysis_client as sa


def refresh_ticker(conn, ticker):
    """Pulls both the dividend-research and history pages for one ticker. Returns
    (ok: bool, error: str | None). Never raises -- failures are logged and reported
    back to the caller so refresh_all() can keep going with other tickers."""
    db.upsert_ticker(conn, ticker)
    ok = True
    error = None

    started = datetime.utcnow().isoformat()
    try:
        result = sa.fetch_dividend_page(ticker)
        stats = result["stats"]
        db.insert_dividend_research(conn, ticker, stats, source_url=sa.dividend_url(ticker))
        db.upsert_dividend_payments(conn, ticker, result["payments"])
        db.upsert_ticker(conn, ticker, payout_frequency=stats.get("payout_frequency"))
        db.log_refresh(conn, ticker, "research", "ok", None, started, datetime.utcnow().isoformat())
    except Exception as exc:  # noqa: BLE001 -- must not abort refresh_all() for one bad ticker
        ok = False
        error = str(exc)
        db.log_refresh(conn, ticker, "research", "error", error, started, datetime.utcnow().isoformat())

    started = datetime.utcnow().isoformat()
    try:
        rows = sa.fetch_history_page(ticker)
        db.upsert_price_history(conn, ticker, rows)
        db.log_refresh(conn, ticker, "history", "ok", None, started, datetime.utcnow().isoformat())
    except Exception as exc:  # noqa: BLE001
        ok = False
        error = (error + "; " if error else "") + str(exc)
        db.log_refresh(conn, ticker, "history", "error", str(exc), started, datetime.utcnow().isoformat())

    return ok, error


def refresh_all(conn, tickers=None):
    """Refreshes every ticker referenced by a holding (Feature 5), or an explicit
    ticker list. Rate-limited between tickers to be polite to stockanalysis.com."""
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
