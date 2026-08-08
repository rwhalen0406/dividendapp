from flask import Flask, jsonify, render_template, request

import analysis
import config
import db
import sync

app = Flask(__name__)
app.secret_key = config.FLASK_SECRET_KEY

db.init_db()


# --- pages -------------------------------------------------------------------

@app.route("/")
def index():
    with db.get_connection() as conn:
        accounts = db.list_accounts(conn)
        holdings = db.list_holdings(conn)
        last_refresh = db.get_last_refresh(conn)
        tickers = {}
        for h in holdings:
            if h["ticker"] not in tickers:
                tickers[h["ticker"]] = db.get_ticker(conn, h["ticker"]) or {}

    accounts_view = []
    total_value = 0.0
    for a in accounts:
        a_holdings = [h for h in holdings if h["account_id"] == a["id"]]
        value = sum(h["shares"] * (tickers.get(h["ticker"], {}).get("last_price") or 0) for h in a_holdings)
        total_value += value
        accounts_view.append({**a, "holding_count": len(a_holdings), "value": round(value, 2)})

    return render_template(
        "index.html",
        accounts=accounts_view,
        total_value=round(total_value, 2),
        has_data=bool(accounts),
        last_refresh=last_refresh,
    )


@app.route("/research/<ticker>")
def research_page(ticker):
    ticker = ticker.upper()
    with db.get_connection() as conn:
        sync.ensure_fresh(conn, ticker)
        research = db.get_latest_dividend_research(conn, ticker)
        payments = db.get_dividend_payments(conn, ticker)
        ticker_row = db.get_ticker(conn, ticker)
    return render_template("research.html", ticker=ticker, research=research, payments=payments, ticker_row=ticker_row)


@app.route("/history/<ticker>")
def history_page(ticker):
    ticker = ticker.upper()
    with db.get_connection() as conn:
        sync.ensure_fresh(conn, ticker)
        ticker_row = db.get_ticker(conn, ticker)
    return render_template("history.html", ticker=ticker, ticker_row=ticker_row)


@app.route("/analysis")
def analysis_page():
    with db.get_connection() as conn:
        known_tickers = db.list_known_tickers(conn)
    return render_template("analysis.html", known_tickers=known_tickers)


@app.route("/portfolio")
def portfolio_page():
    with db.get_connection() as conn:
        accounts = db.list_accounts(conn)
        holdings_by_account = {a["id"]: db.list_holdings(conn, a["id"]) for a in accounts}
        tickers = {h["ticker"]: db.get_ticker(conn, h["ticker"]) for hs in holdings_by_account.values() for h in hs}
    return render_template("portfolio.html", accounts=accounts, holdings_by_account=holdings_by_account, tickers=tickers)


# --- research / history API ----------------------------------------------------

@app.route("/api/research/<ticker>")
def api_research(ticker):
    ticker = ticker.upper()
    with db.get_connection() as conn:
        research = db.get_latest_dividend_research(conn, ticker)
        if research is None:
            return jsonify({"error": f"No cached research for {ticker} yet"}), 404
        payments = db.get_dividend_payments(conn, ticker)
    return jsonify({"research": research, "payments": payments})


@app.route("/api/research/<ticker>/refresh", methods=["POST"])
def api_research_refresh(ticker):
    ticker = ticker.upper()
    with db.get_connection() as conn:
        ok, error = sync.refresh_ticker(conn, ticker)
        research = db.get_latest_dividend_research(conn, ticker)
        payments = db.get_dividend_payments(conn, ticker)
    if not ok:
        return jsonify({"error": error, "research": research, "payments": payments}), 502
    return jsonify({"research": research, "payments": payments})


@app.route("/api/history/<ticker>")
def api_history(ticker):
    ticker = ticker.upper()
    range_arg = request.args.get("range", "5y")
    since = _range_to_since_date(range_arg)
    with db.get_connection() as conn:
        rows = db.get_price_history(conn, ticker, since_date=since)
    return jsonify({"ticker": ticker, "range": range_arg, "rows": rows})


@app.route("/api/history/<ticker>/refresh", methods=["POST"])
def api_history_refresh(ticker):
    ticker = ticker.upper()
    with db.get_connection() as conn:
        ok, error = sync.refresh_ticker(conn, ticker)
        rows = db.get_price_history(conn, ticker)
    if not ok:
        return jsonify({"error": error, "count": len(rows)}), 502
    return jsonify({"count": len(rows)})


@app.route("/api/refresh_all", methods=["POST"])
def api_refresh_all():
    with db.get_connection() as conn:
        result = sync.refresh_all(conn)
    return jsonify(result)


def _range_to_since_date(range_arg):
    from datetime import date, timedelta

    days = {"1m": 30, "6m": 182, "ytd": None, "1y": 365, "5y": 365 * 5, "max": None}.get(range_arg, 365 * 5)
    if range_arg == "ytd":
        return date(date.today().year, 1, 1).isoformat()
    if days is None:
        return None
    return (date.today() - timedelta(days=days)).isoformat()


# --- analysis API --------------------------------------------------------------

@app.route("/api/analysis", methods=["POST"])
def api_analysis():
    body = request.get_json(force=True) or {}
    ticker = str(body.get("ticker", "")).upper().strip()
    amount = body.get("amount")
    if not ticker or not amount or float(amount) <= 0:
        return jsonify({"error": "ticker and a positive amount are required"}), 400

    with db.get_connection() as conn:
        sync.ensure_fresh(conn, ticker)
        ticker_row = db.get_ticker(conn, ticker)
        price_history = db.get_price_history(conn, ticker)
        dividend_payments = db.get_dividend_payments(conn, ticker)

    if not ticker_row or not price_history:
        return jsonify({"error": f"Could not load data for {ticker}"}), 502

    try:
        result = analysis.analyze_ticker(ticker_row, price_history, dividend_payments, float(amount))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 502
    return jsonify(result)


# --- portfolio API ---------------------------------------------------------------

@app.route("/api/accounts", methods=["GET", "POST"])
def api_accounts():
    if request.method == "POST":
        body = request.get_json(force=True) or {}
        name = str(body.get("name", "")).strip()
        if not name:
            return jsonify({"error": "name is required"}), 400
        with db.get_connection() as conn:
            account_id = db.create_account(conn, name)
        return jsonify({"id": account_id, "name": name}), 201

    with db.get_connection() as conn:
        return jsonify(db.list_accounts(conn))


@app.route("/api/accounts/<int:account_id>", methods=["PUT", "DELETE"])
def api_account_detail(account_id):
    if request.method == "DELETE":
        with db.get_connection() as conn:
            db.delete_account(conn, account_id)
        return jsonify({"ok": True})

    body = request.get_json(force=True) or {}
    name = str(body.get("name", "")).strip()
    if not name:
        return jsonify({"error": "name is required"}), 400
    with db.get_connection() as conn:
        db.update_account(conn, account_id, name)
    return jsonify({"id": account_id, "name": name})


@app.route("/api/accounts/<int:account_id>/holdings", methods=["POST"])
def api_create_holding(account_id):
    body = request.get_json(force=True) or {}
    ticker = str(body.get("ticker", "")).upper().strip()
    if not ticker:
        return jsonify({"error": "ticker is required"}), 400

    with db.get_connection() as conn:
        if db.get_ticker(conn, ticker) is None:
            sync.refresh_ticker(conn, ticker)
        holding_id = db.create_holding(
            conn,
            account_id,
            ticker,
            shares=float(body.get("shares", 0)),
            dividend_reinvest=bool(body.get("dividend_reinvest", True)),
            continue_buying=bool(body.get("continue_buying", False)),
            monthly_buy_amount=float(body.get("monthly_buy_amount", 0)),
        )
        holding = db.get_holding(conn, holding_id)
    return jsonify(holding), 201


@app.route("/api/holdings/<int:holding_id>", methods=["PUT", "DELETE"])
def api_holding_detail(holding_id):
    if request.method == "DELETE":
        with db.get_connection() as conn:
            db.delete_holding(conn, holding_id)
        return jsonify({"ok": True})

    body = request.get_json(force=True) or {}
    allowed = {"shares", "dividend_reinvest", "continue_buying", "monthly_buy_amount"}
    fields = {k: v for k, v in body.items() if k in allowed}
    with db.get_connection() as conn:
        db.update_holding(conn, holding_id, **fields)
        holding = db.get_holding(conn, holding_id)
    return jsonify(holding)


@app.route("/api/portfolio/project", methods=["POST"])
def api_portfolio_project():
    body = request.get_json(force=True) or {}
    as_of_date = body.get("as_of_date")
    if not as_of_date:
        return jsonify({"error": "as_of_date is required (YYYY-MM-DD)"}), 400

    with db.get_connection() as conn:
        holdings = db.list_holdings(conn)
        bundles = []
        for h in holdings:
            ticker_row = db.get_ticker(conn, h["ticker"]) or {}
            price_history = db.get_price_history(conn, h["ticker"])
            dividend_payments = db.get_dividend_payments(conn, h["ticker"])
            bundles.append((h, ticker_row, price_history, dividend_payments))

    try:
        result = analysis.project_portfolio(bundles, as_of_date)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 502
    return jsonify(result)


if __name__ == "__main__":
    app.run(host=config.HOST, port=config.PORT, debug=config.FLASK_DEBUG)
