"""Fetches and parses stockanalysis.com ETF dividend/history pages.

IMPORTANT -- Phase 0 verification not yet done: this module was written without live
access to stockanalysis.com (the environment that authored it had that domain blocked
at the network layer). The parsing logic below is a best-effort implementation based on
the page's general shape (a labeled summary-stat grid plus one or more HTML <table>
elements), NOT a verified-against-the-real-DOM scrape. Before relying on this:

  1. Just use the app normally (click Refresh, or add a holding) from a machine that
     can reach stockanalysis.com. Every fetch -- success or failure -- saves the raw
     HTML it received to data/debug_html/<TICKER>_dividend.html and
     data/debug_html/<TICKER>_history.html (see `_save_debug_html` below), overwriting
     on each pull. If the parsed data in the app looks wrong, open those two files
     (or `python -m stockanalysis_client SCHD` for a quick CLI check) to see exactly
     what the scraper saw.
  2. If fields are missing or tables look wrong, check the saved HTML for whether the
     page embeds a `<script id="__NEXT_DATA__" type="application/json">` blob or calls
     an internal JSON API client-side -- if so, prefer parsing that directly instead of
     the HTML table/label scraping here, it's far more stable across redesigns.
     Otherwise adjust `_STAT_LABELS` / `_read_tables` / the table column maps below to
     match the real markup.
  3. Once fixed, copy a saved HTML file into tests/fixtures/ and add a regression test
     pinning the parse output, so a future site redesign fails a test instead of
     silently returning wrong numbers.

Also check https://stockanalysis.com/robots.txt before scraping in earnest.
"""
import os
import re
import time
from datetime import datetime
from io import StringIO

import pandas as pd
import requests
from bs4 import BeautifulSoup

import config

_SESSION = requests.Session()
_SESSION.headers.update({"User-Agent": config.SCRAPER_USER_AGENT})

_MAX_RETRIES = 3
_RETRY_BACKOFF_SECONDS = 2


class ScrapeError(Exception):
    """Raised when a page can't be fetched or parsed into usable data."""


def _get(url):
    last_exc = None
    for attempt in range(_MAX_RETRIES):
        try:
            resp = _SESSION.get(url, timeout=20)
        except requests.RequestException as exc:
            last_exc = exc
        else:
            if resp.status_code == 200:
                return resp.text
            if resp.status_code == 429 or resp.status_code >= 500:
                last_exc = ScrapeError(f"HTTP {resp.status_code} from {url}")
            elif resp.status_code == 403:
                raise ScrapeError(
                    f"HTTP 403 from {url} -- scraping may be blocked; check robots.txt "
                    "and consider the paid stockanalysis.com API instead."
                )
            else:
                raise ScrapeError(f"HTTP {resp.status_code} from {url}")
        time.sleep(_RETRY_BACKOFF_SECONDS * (2 ** attempt))
    raise ScrapeError(f"Failed to fetch {url} after {_MAX_RETRIES} attempts: {last_exc}")


def dividend_url(ticker):
    return f"{config.STOCKANALYSIS_BASE}/etf/{ticker.lower()}/dividend/"


def history_url(ticker):
    return f"{config.STOCKANALYSIS_BASE}/etf/{ticker.lower()}/history/"


def _save_debug_html(ticker, page, html):
    """Saves whatever HTML was actually fetched, before any parsing is attempted, so
    a parse failure/wrong-data bug can be diagnosed from data/debug_html/ instead of
    requiring a separate manual curl. Each (ticker, page) overwrites the previous
    pull -- this is a live snapshot for debugging, not a history."""
    if not config.SAVE_DEBUG_HTML:
        return
    os.makedirs(config.DEBUG_HTML_DIR, exist_ok=True)
    path = os.path.join(config.DEBUG_HTML_DIR, f"{ticker.upper()}_{page}.html")
    with open(path, "w", encoding="utf-8") as f:
        f.write(html)


def fetch_dividend_page(ticker):
    html = _get(dividend_url(ticker))
    _save_debug_html(ticker, "dividend", html)
    return parse_dividend_page(html, source_url=dividend_url(ticker))


def fetch_history_page(ticker):
    html = _get(history_url(ticker))
    _save_debug_html(ticker, "history", html)
    return parse_history_page(html)


# --- parsing -----------------------------------------------------------------

_STAT_LABELS = {
    "dividend_yield_pct": ["Dividend Yield", "Forward Dividend Yield"],
    "annual_dividend": ["Annual Dividend", "Forward Annual Dividend"],
    "payout_frequency": ["Dividend Frequency", "Payout Frequency", "Frequency"],
    "ex_dividend_date": ["Ex-Dividend Date"],
    "dividend_growth_1y_pct": ["1 Year Growth", "Dividend Growth (1Y)"],
    "dividend_growth_3y_pct": ["3 Year Growth", "Dividend Growth (3Y)"],
    "dividend_growth_5y_pct": ["5 Year Growth", "Dividend Growth (5Y)"],
    "payout_ratio_pct": ["Payout Ratio"],
}

_NUM_RE = re.compile(r"-?\d+(?:,\d{3})*(?:\.\d+)?")


def _clean_number(text):
    if text is None:
        return None
    match = _NUM_RE.search(text.replace(",", ""))
    return float(match.group()) if match else None


def _extract_label_value_pairs(soup):
    """Walks the page's visible text and pairs up consecutive non-empty lines as
    (label, value) candidates -- resilient to CSS/class changes since it doesn't
    depend on any selector, only on labels appearing immediately before their value
    in document order (true for typical "stat grid" layouts)."""
    lines = [l.strip() for l in soup.get_text("\n").split("\n") if l.strip()]
    pairs = {}
    for i, line in enumerate(lines[:-1]):
        pairs.setdefault(line.lower(), lines[i + 1])
    return pairs


def _find_stat(pairs, labels):
    for label in labels:
        value = pairs.get(label.lower())
        if value is not None:
            return value
    return None


def _read_tables(html):
    try:
        # flavor="lxml" pins the parser explicitly -- pandas' default flavor list
        # falls back to a bs4+html5lib combo that isn't in requirements.txt, and
        # raises ImportError (not ValueError) when that fallback is missing.
        return pd.read_html(StringIO(html), flavor="lxml")
    except (ValueError, ImportError):
        return []


def parse_dividend_page(html, source_url=""):
    soup = BeautifulSoup(html, "lxml")
    pairs = _extract_label_value_pairs(soup)

    data = {"raw": pairs}
    for field, labels in _STAT_LABELS.items():
        raw_value = _find_stat(pairs, labels)
        if raw_value is None:
            data[field] = None
        elif field == "payout_frequency":
            data[field] = raw_value
        elif field == "ex_dividend_date":
            data[field] = _normalize_date(raw_value)
        else:
            data[field] = _clean_number(raw_value)

    data["declaration_date"] = None
    data["record_date"] = None
    data["payment_date"] = None

    payments = []
    for table in _read_tables(html):
        cols = {str(c).strip().lower() for c in table.columns}
        if "ex-dividend date" in cols or "ex dividend date" in cols:
            payments = _parse_dividend_table(table)
            break

    if not data.get("dividend_yield_pct") and not payments:
        raise ScrapeError(
            f"No recognizable dividend data found at {source_url} -- page structure "
            "may have changed. See module docstring for how to re-verify."
        )

    return {"stats": data, "payments": payments}


def _parse_dividend_table(table):
    table.columns = [str(c).strip().lower() for c in table.columns]
    col_map = {
        "ex-dividend date": "ex_dividend_date",
        "ex dividend date": "ex_dividend_date",
        "cash amount": "cash_amount",
        "amount": "cash_amount",
        "declaration date": "declaration_date",
        "record date": "record_date",
        "payment date": "payment_date",
        "pay date": "payment_date",
    }
    table = table.rename(columns=col_map)
    payments = []
    for _, row in table.iterrows():
        ex_date = _normalize_date(str(row.get("ex_dividend_date", "")))
        cash = _clean_number(str(row.get("cash_amount", "")))
        if not ex_date or cash is None:
            continue
        payments.append(
            {
                "ex_dividend_date": ex_date,
                "cash_amount": cash,
                "declaration_date": _normalize_date(str(row.get("declaration_date", ""))),
                "record_date": _normalize_date(str(row.get("record_date", ""))),
                "payment_date": _normalize_date(str(row.get("payment_date", ""))),
            }
        )
    return payments


def parse_history_page(html):
    tables = _read_tables(html)
    best = None
    for table in tables:
        cols = {str(c).strip().lower() for c in table.columns}
        if "date" in cols and "close" in cols and len(table) > (len(best) if best is not None else 0):
            best = table
    if best is None:
        raise ScrapeError("No recognizable price history table found -- page structure may have changed.")

    best.columns = [str(c).strip().lower() for c in best.columns]
    rows = []
    for _, row in best.iterrows():
        date = _normalize_date(str(row.get("date", "")))
        close = _clean_number(str(row.get("close", "")))
        if not date or close is None:
            continue
        rows.append(
            {
                "date": date,
                "open": _clean_number(str(row.get("open", ""))),
                "high": _clean_number(str(row.get("high", ""))),
                "low": _clean_number(str(row.get("low", ""))),
                "close": close,
                "volume": int(_clean_number(str(row.get("volume", "")))) if row.get("volume") is not None and _clean_number(str(row.get("volume", ""))) is not None else None,
            }
        )
    return rows


def _normalize_date(text):
    if not text:
        return None
    text = text.strip()
    for fmt in ("%b %d, %Y", "%B %d, %Y", "%Y-%m-%d", "%m/%d/%Y"):
        try:
            return datetime.strptime(text, fmt).date().isoformat()
        except ValueError:
            continue
    return None


if __name__ == "__main__":
    import sys

    if len(sys.argv) != 2:
        print("Usage: python -m stockanalysis_client TICKER")
        sys.exit(1)
    ticker = sys.argv[1].upper()
    print(f"Fetching {dividend_url(ticker)} ...")
    print(fetch_dividend_page(ticker))
    print(f"Fetching {history_url(ticker)} ...")
    print(fetch_history_page(ticker)[:5])
