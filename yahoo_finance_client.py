"""Fetches price history and dividend data from Yahoo Finance via the `yfinance` library.

Replaces the earlier stockanalysis.com HTML scraper. `yfinance` wraps Yahoo's internal
chart API (structured JSON, not arbitrary HTML markup) and is a widely-used, actively
maintained library that already handles Yahoo's session/rate-limit quirks -- far less
fragile than hand-rolled HTML table scraping of a site with no public API.

One call, `yf.Ticker(ticker).history(...)`, returns a single DataFrame with OHLCV *and*
a Dividends column (non-zero on ex-dividend dates) -- covering both "price history" and
"dividend payment history" in one shot, no separate page/table to parse.

We deliberately avoid relying on `yf.Ticker().info` / `.get_info()` for anything on the
critical path: it's a separate, slower endpoint that's known to be flaky/partial. The
only thing pulled from it is `payout_ratio_pct` and the fund's display name, both
best-effort -- a failure there never blocks a refresh.
"""
import json
import os
import time
from datetime import date, timedelta

import pandas as pd
import yfinance as yf

import config

_MAX_RETRIES = 3
_RETRY_BACKOFF_SECONDS = 2
_DEFAULT_PERIOD = "10y"


class DataError(Exception):
    """Raised when Yahoo Finance data can't be fetched or is unusable."""


def profile_url(ticker):
    return f"https://finance.yahoo.com/quote/{ticker.upper()}/"


def _save_debug_data(ticker, df=None, info=None):
    """Saves whatever was actually fetched (overwriting the previous pull) so a bad
    result can be diagnosed by looking at data/debug_data/ instead of guessing."""
    if not config.SAVE_DEBUG_DATA:
        return
    os.makedirs(config.DEBUG_DATA_DIR, exist_ok=True)
    if df is not None:
        df.to_csv(os.path.join(config.DEBUG_DATA_DIR, f"{ticker}_history.csv"))
    if info:
        with open(os.path.join(config.DEBUG_DATA_DIR, f"{ticker}_info.json"), "w") as f:
            json.dump(info, f, indent=2, default=str)


def _history_with_retry(ticker, period=_DEFAULT_PERIOD):
    last_exc = None
    for attempt in range(_MAX_RETRIES):
        try:
            df = yf.Ticker(ticker).history(period=period, interval="1d", auto_adjust=False)
        except Exception as exc:  # yfinance's failure modes vary (network, rate limit, bad ticker) -- retry any of them
            last_exc = exc
        else:
            if df is not None and not df.empty:
                return df
            last_exc = DataError(
                f"No price data returned for {ticker} -- check the ticker is valid and "
                "actively traded."
            )
        time.sleep(_RETRY_BACKOFF_SECONDS * (2 ** attempt))
    raise DataError(f"Failed to fetch Yahoo Finance history for {ticker} after {_MAX_RETRIES} attempts: {last_exc}")


def _best_effort_info(ticker):
    try:
        return yf.Ticker(ticker).get_info() or {}
    except Exception:
        return {}


def _none_if_nan(value):
    return None if value is None or pd.isna(value) else float(value)


def _infer_payout_frequency(dividend_dates):
    """Median gap between the last several payments -> a payout_frequency string
    matching analysis.py's _PAYOUT_MONTHS lookup keys."""
    if len(dividend_dates) < 2:
        return None
    recent = sorted(dividend_dates)[-9:]  # last ~9 payments is enough to see the cadence
    gaps = sorted((b - a).days for a, b in zip(recent, recent[1:]))
    median_gap = gaps[len(gaps) // 2]
    if median_gap <= 45:
        return "monthly"
    if median_gap <= 135:
        return "quarterly"
    if median_gap <= 270:
        return "semi-annual"
    return "annual"


def fetch_ticker_data(ticker, period=_DEFAULT_PERIOD):
    """Returns {"name", "price_history": [...], "dividend_payments": [...], "stats": {...}}."""
    ticker = ticker.upper()
    df = _history_with_retry(ticker, period)
    _save_debug_data(ticker, df=df)

    price_history = []
    dividend_payments = []
    for idx, row in df.iterrows():
        close = row.get("Close")
        if pd.isna(close):
            continue
        row_date = idx.date().isoformat()
        price_history.append(
            {
                "date": row_date,
                "open": _none_if_nan(row.get("Open")),
                "high": _none_if_nan(row.get("High")),
                "low": _none_if_nan(row.get("Low")),
                "close": float(close),
                "volume": int(row["Volume"]) if not pd.isna(row.get("Volume")) else None,
            }
        )
        dividend = row.get("Dividends")
        if dividend and not pd.isna(dividend) and dividend > 0:
            dividend_payments.append({"ex_dividend_date": row_date, "cash_amount": float(dividend)})

    if not price_history:
        raise DataError(f"No usable price rows for {ticker} after filtering.")

    current_price = price_history[-1]["close"]
    cutoff = date.fromisoformat(price_history[-1]["date"]) - timedelta(days=365)
    ttm_dividend = sum(
        p["cash_amount"] for p in dividend_payments if date.fromisoformat(p["ex_dividend_date"]) > cutoff
    )
    payout_frequency = _infer_payout_frequency(
        [date.fromisoformat(p["ex_dividend_date"]) for p in dividend_payments]
    )

    info = _best_effort_info(ticker)
    _save_debug_data(ticker, info=info)
    payout_ratio = info.get("payoutRatio")

    stats = {
        "dividend_yield_pct": round(ttm_dividend / current_price * 100, 4) if current_price else None,
        "annual_dividend": round(ttm_dividend, 4),
        "payout_frequency": payout_frequency,
        "ex_dividend_date": dividend_payments[-1]["ex_dividend_date"] if dividend_payments else None,
        "dividend_growth_1y_pct": None,
        "dividend_growth_3y_pct": None,
        "dividend_growth_5y_pct": None,
        "payout_ratio_pct": round(payout_ratio * 100, 2) if payout_ratio is not None else None,
        "raw": {"price_rows": len(price_history), "dividend_events": len(dividend_payments)},
    }

    return {
        "name": info.get("shortName") or info.get("longName"),
        "price_history": price_history,
        "dividend_payments": dividend_payments,
        "stats": stats,
    }


if __name__ == "__main__":
    import sys

    if len(sys.argv) != 2:
        print("Usage: python -m yahoo_finance_client TICKER")
        sys.exit(1)
    result = fetch_ticker_data(sys.argv[1].upper())
    print("name:", result["name"])
    print("stats:", result["stats"])
    print("price_history rows:", len(result["price_history"]), "-- latest:", result["price_history"][-1])
    print("dividend_payments:", len(result["dividend_payments"]), "-- latest:", result["dividend_payments"][-1:])
