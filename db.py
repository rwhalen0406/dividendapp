"""SQLite storage layer. See docs/architecture-spec.md section 2 for schema rationale."""
import json
import os
import sqlite3
from contextlib import contextmanager

import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS tickers (
    ticker              TEXT PRIMARY KEY,
    name                TEXT,
    last_price          REAL,
    last_price_date     TEXT,
    payout_frequency    TEXT,
    created_at          TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at          TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS dividend_research (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    ticker                  TEXT NOT NULL REFERENCES tickers(ticker),
    pulled_at               TEXT NOT NULL DEFAULT (datetime('now')),
    dividend_yield_pct      REAL,
    annual_dividend         REAL,
    payout_frequency        TEXT,
    ex_dividend_date        TEXT,
    declaration_date        TEXT,
    record_date             TEXT,
    payment_date            TEXT,
    dividend_growth_1y_pct  REAL,
    dividend_growth_3y_pct  REAL,
    dividend_growth_5y_pct  REAL,
    payout_ratio_pct        REAL,
    source_url              TEXT NOT NULL,
    raw_json                TEXT
);
CREATE INDEX IF NOT EXISTS idx_dividend_research_ticker_time
    ON dividend_research(ticker, pulled_at DESC);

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

CREATE TABLE IF NOT EXISTS price_history (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ticker      TEXT NOT NULL REFERENCES tickers(ticker),
    date        TEXT NOT NULL,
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

CREATE TABLE IF NOT EXISTS accounts (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL,
    created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS holdings (
    id                    INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id            INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    ticker                TEXT NOT NULL REFERENCES tickers(ticker),
    shares                REAL NOT NULL DEFAULT 0,
    dividend_reinvest     INTEGER NOT NULL DEFAULT 1,
    continue_buying       INTEGER NOT NULL DEFAULT 0,
    monthly_buy_amount    REAL NOT NULL DEFAULT 0,
    created_at            TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at            TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE(account_id, ticker)
);

CREATE TABLE IF NOT EXISTS refresh_log (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    ticker        TEXT,
    kind          TEXT NOT NULL,
    status        TEXT NOT NULL,
    error_message TEXT,
    started_at    TEXT NOT NULL,
    finished_at   TEXT NOT NULL
);
"""


def init_db():
    os.makedirs(config.DATA_DIR, exist_ok=True)
    with get_connection() as conn:
        conn.executescript(SCHEMA)


@contextmanager
def get_connection():
    conn = sqlite3.connect(config.DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


# --- tickers ---------------------------------------------------------------

def upsert_ticker(conn, ticker, name=None, last_price=None, last_price_date=None, payout_frequency=None):
    conn.execute(
        """INSERT INTO tickers (ticker, name, last_price, last_price_date, payout_frequency, updated_at)
           VALUES (?, ?, ?, ?, ?, datetime('now'))
           ON CONFLICT(ticker) DO UPDATE SET
             name = COALESCE(excluded.name, tickers.name),
             last_price = COALESCE(excluded.last_price, tickers.last_price),
             last_price_date = COALESCE(excluded.last_price_date, tickers.last_price_date),
             payout_frequency = COALESCE(excluded.payout_frequency, tickers.payout_frequency),
             updated_at = datetime('now')""",
        (ticker, name, last_price, last_price_date, payout_frequency),
    )


def get_ticker(conn, ticker):
    row = conn.execute("SELECT * FROM tickers WHERE ticker = ?", (ticker,)).fetchone()
    return dict(row) if row else None


def list_known_tickers(conn):
    rows = conn.execute("SELECT ticker FROM tickers ORDER BY ticker").fetchall()
    return [r["ticker"] for r in rows]


def list_holding_tickers(conn):
    """Distinct tickers referenced by any holding -- what refresh_all() should pull."""
    rows = conn.execute("SELECT DISTINCT ticker FROM holdings ORDER BY ticker").fetchall()
    return [r["ticker"] for r in rows]


# --- dividend research -------------------------------------------------------

def insert_dividend_research(conn, ticker, data, source_url):
    conn.execute(
        """INSERT INTO dividend_research
           (ticker, dividend_yield_pct, annual_dividend, payout_frequency, ex_dividend_date,
            declaration_date, record_date, payment_date, dividend_growth_1y_pct,
            dividend_growth_3y_pct, dividend_growth_5y_pct, payout_ratio_pct, source_url, raw_json)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            ticker,
            data.get("dividend_yield_pct"),
            data.get("annual_dividend"),
            data.get("payout_frequency"),
            data.get("ex_dividend_date"),
            data.get("declaration_date"),
            data.get("record_date"),
            data.get("payment_date"),
            data.get("dividend_growth_1y_pct"),
            data.get("dividend_growth_3y_pct"),
            data.get("dividend_growth_5y_pct"),
            data.get("payout_ratio_pct"),
            source_url,
            json.dumps(data.get("raw", {})),
        ),
    )


def get_latest_dividend_research(conn, ticker):
    row = conn.execute(
        "SELECT * FROM dividend_research WHERE ticker = ? ORDER BY pulled_at DESC LIMIT 1",
        (ticker,),
    ).fetchone()
    return dict(row) if row else None


def upsert_dividend_payments(conn, ticker, payments):
    for p in payments:
        conn.execute(
            """INSERT INTO dividend_payments
               (ticker, ex_dividend_date, cash_amount, declaration_date, record_date, payment_date)
               VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT(ticker, ex_dividend_date) DO UPDATE SET
                 cash_amount = excluded.cash_amount,
                 declaration_date = excluded.declaration_date,
                 record_date = excluded.record_date,
                 payment_date = excluded.payment_date,
                 pulled_at = datetime('now')""",
            (
                ticker,
                p["ex_dividend_date"],
                p["cash_amount"],
                p.get("declaration_date"),
                p.get("record_date"),
                p.get("payment_date"),
            ),
        )


def get_dividend_payments(conn, ticker, since_date=None):
    if since_date:
        rows = conn.execute(
            """SELECT * FROM dividend_payments WHERE ticker = ? AND ex_dividend_date >= ?
               ORDER BY ex_dividend_date DESC""",
            (ticker, since_date),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM dividend_payments WHERE ticker = ? ORDER BY ex_dividend_date DESC",
            (ticker,),
        ).fetchall()
    return [dict(r) for r in rows]


# --- price history -----------------------------------------------------------

def upsert_price_history(conn, ticker, rows):
    for r in rows:
        conn.execute(
            """INSERT INTO price_history (ticker, date, open, high, low, close, volume)
               VALUES (?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(ticker, date) DO UPDATE SET
                 open = excluded.open, high = excluded.high, low = excluded.low,
                 close = excluded.close, volume = excluded.volume, pulled_at = datetime('now')""",
            (ticker, r["date"], r.get("open"), r.get("high"), r.get("low"), r["close"], r.get("volume")),
        )
    latest = max(rows, key=lambda r: r["date"]) if rows else None
    if latest:
        upsert_ticker(conn, ticker, last_price=latest["close"], last_price_date=latest["date"])


def get_price_history(conn, ticker, since_date=None):
    if since_date:
        rows = conn.execute(
            "SELECT * FROM price_history WHERE ticker = ? AND date >= ? ORDER BY date ASC",
            (ticker, since_date),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM price_history WHERE ticker = ? ORDER BY date ASC", (ticker,)
        ).fetchall()
    return [dict(r) for r in rows]


# --- accounts & holdings -------------------------------------------------------

def create_account(conn, name):
    cur = conn.execute("INSERT INTO accounts (name) VALUES (?)", (name,))
    return cur.lastrowid


def list_accounts(conn):
    rows = conn.execute("SELECT * FROM accounts ORDER BY created_at").fetchall()
    return [dict(r) for r in rows]


def update_account(conn, account_id, name):
    conn.execute("UPDATE accounts SET name = ? WHERE id = ?", (name, account_id))


def delete_account(conn, account_id):
    conn.execute("DELETE FROM accounts WHERE id = ?", (account_id,))


def create_holding(conn, account_id, ticker, shares, dividend_reinvest, continue_buying, monthly_buy_amount):
    cur = conn.execute(
        """INSERT INTO holdings (account_id, ticker, shares, dividend_reinvest, continue_buying, monthly_buy_amount)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (account_id, ticker, shares, int(dividend_reinvest), int(continue_buying), monthly_buy_amount),
    )
    return cur.lastrowid


def update_holding(conn, holding_id, **fields):
    if not fields:
        return
    for boolean_field in ("dividend_reinvest", "continue_buying"):
        if boolean_field in fields:
            fields[boolean_field] = int(fields[boolean_field])
    assignments = ", ".join(f"{k} = ?" for k in fields)
    params = list(fields.values()) + [holding_id]
    conn.execute(
        f"UPDATE holdings SET {assignments}, updated_at = datetime('now') WHERE id = ?", params
    )


def delete_holding(conn, holding_id):
    conn.execute("DELETE FROM holdings WHERE id = ?", (holding_id,))


def list_holdings(conn, account_id=None):
    if account_id is not None:
        rows = conn.execute(
            "SELECT * FROM holdings WHERE account_id = ? ORDER BY ticker", (account_id,)
        ).fetchall()
    else:
        rows = conn.execute("SELECT * FROM holdings ORDER BY account_id, ticker").fetchall()
    return [dict(r) for r in rows]


def get_holding(conn, holding_id):
    row = conn.execute("SELECT * FROM holdings WHERE id = ?", (holding_id,)).fetchone()
    return dict(row) if row else None


# --- refresh log ---------------------------------------------------------------

def log_refresh(conn, ticker, kind, status, error_message, started_at, finished_at):
    conn.execute(
        """INSERT INTO refresh_log (ticker, kind, status, error_message, started_at, finished_at)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (ticker, kind, status, error_message, started_at, finished_at),
    )


def get_last_refresh(conn):
    row = conn.execute("SELECT * FROM refresh_log ORDER BY id DESC LIMIT 1").fetchone()
    return dict(row) if row else None


def has_any_data(conn):
    row = conn.execute("SELECT COUNT(*) AS c FROM tickers").fetchone()
    return row["c"] > 0
