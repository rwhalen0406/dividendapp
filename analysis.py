"""Pure calculations over cached data -- no network calls in this module.

See docs/architecture-spec.md section 6 for the derivation of each formula.
"""
import math
from collections import defaultdict
from datetime import date, datetime, timedelta

_PAYOUT_MONTHS = {
    "monthly": list(range(1, 13)),
    "quarterly": [3, 6, 9, 12],
    "semi-annual": [6, 12],
    "annual": [12],
}
_PAYOUTS_PER_YEAR = {"monthly": 12, "quarterly": 4, "semi-annual": 2, "annual": 1}


def _parse_date(s):
    return datetime.strptime(s, "%Y-%m-%d").date() if isinstance(s, str) else s


def compute_appreciation_rate(price_history, lookback_years=5):
    """CAGR over the available history, capped to lookback_years if there's more data
    than that so a fund's earliest, thinnest-traded years don't dominate."""
    if len(price_history) < 2:
        return None, 0

    rows = sorted(price_history, key=lambda r: r["date"])
    last = rows[-1]
    cutoff = _parse_date(last["date"]) - timedelta(days=int(lookback_years * 365.25))
    windowed = [r for r in rows if _parse_date(r["date"]) >= cutoff] or rows
    first = windowed[0]

    years = (_parse_date(last["date"]) - _parse_date(first["date"])).days / 365.25
    if years <= 0 or first["close"] <= 0:
        return None, years
    rate = (last["close"] / first["close"]) ** (1 / years) - 1
    return rate, round(years, 2)


def compute_dividend_growth_rate(dividend_payments):
    """CAGR of total dividend paid per calendar year, across whatever years of payment
    history are available. Returns None if fewer than 2 distinct calendar years exist."""
    if not dividend_payments:
        return None

    by_year = defaultdict(float)
    for p in dividend_payments:
        year = _parse_date(p["ex_dividend_date"]).year
        by_year[year] += p["cash_amount"]

    years = sorted(by_year)
    if len(years) < 2:
        return None
    # Drop the first and last calendar years if they look like partial years (fewer
    # payments than the modal payment count for that ticker) so a stub year doesn't
    # distort the growth rate.
    counts = defaultdict(int)
    for p in dividend_payments:
        counts[_parse_date(p["ex_dividend_date"]).year] += 1
    modal_count = max(counts.values())
    usable_years = [y for y in years if counts[y] >= modal_count] or years
    if len(usable_years) < 2:
        return None

    first_year, last_year = usable_years[0], usable_years[-1]
    span = last_year - first_year
    if span <= 0 or by_year[first_year] <= 0:
        return None
    return (by_year[last_year] / by_year[first_year]) ** (1 / span) - 1


def ttm_dividend(dividend_payments, as_of=None):
    """Trailing-twelve-month total dividend per share as of the latest payment (or a
    given date)."""
    if not dividend_payments:
        return 0.0
    as_of = as_of or max(_parse_date(p["ex_dividend_date"]) for p in dividend_payments)
    cutoff = as_of - timedelta(days=365)
    return sum(
        p["cash_amount"] for p in dividend_payments if cutoff < _parse_date(p["ex_dividend_date"]) <= as_of
    )


def analyze_ticker(ticker_row, price_history, dividend_payments, investment_amount, horizons=(5, 10, 15, 20)):
    """Feature 3: static buy-and-hold analysis + projection table for one ticker.

    Deliberately does NOT model reinvestment -- share count stays fixed at the
    initially-purchased amount for every horizon. Reinvestment/DRIP modeling lives in
    project_portfolio() below, for the Portfolio feature.
    """
    current_price = ticker_row.get("last_price")
    if not current_price:
        rows = sorted(price_history, key=lambda r: r["date"])
        current_price = rows[-1]["close"] if rows else None
    if not current_price:
        raise ValueError(f"No price data available for {ticker_row.get('ticker')}")

    appreciation_rate, window_years = compute_appreciation_rate(price_history)
    dividend_growth_rate = compute_dividend_growth_rate(dividend_payments)
    annual_dividend = ttm_dividend(dividend_payments)

    shares_purchased = investment_amount / current_price
    avg_dividend_pct = (annual_dividend / current_price * 100) if current_price else None

    projections = []
    for years in horizons:
        projected_price = (
            current_price * (1 + appreciation_rate) ** years if appreciation_rate is not None else None
        )
        if dividend_growth_rate is not None:
            projected_annual_div = annual_dividend * (1 + dividend_growth_rate) ** years
        else:
            projected_annual_div = annual_dividend  # flat projection if growth can't be estimated
        projected_monthly_dividend = shares_purchased * projected_annual_div / 12
        projections.append(
            {
                "years": years,
                "projected_price": _round(projected_price),
                "projected_annual_dividend_per_share": _round(projected_annual_div),
                "projected_monthly_dividend": _round(projected_monthly_dividend),
            }
        )

    return {
        "ticker": ticker_row.get("ticker"),
        "current_price": _round(current_price),
        "shares_purchased": _round(shares_purchased, 3),
        "avg_annual_appreciation_pct": _round(appreciation_rate * 100) if appreciation_rate is not None else None,
        "avg_dividend_pct": _round(avg_dividend_pct),
        "avg_dividend_dollar": _round(annual_dividend, 4),
        "history_window_years": window_years,
        "projections": projections,
    }


def project_holding(holding, ticker_row, price_history, dividend_payments, as_of_date):
    """Feature 4: monthly time-stepped DRIP simulation for one holding.

    See docs/architecture-spec.md section 6.4 for the formula this implements.
    """
    current_price = ticker_row.get("last_price")
    if not current_price:
        rows = sorted(price_history, key=lambda r: r["date"])
        current_price = rows[-1]["close"] if rows else None
    if not current_price:
        raise ValueError(f"No price data available for {holding.get('ticker')}")

    appreciation_rate, _ = compute_appreciation_rate(price_history)
    dividend_growth_rate = compute_dividend_growth_rate(dividend_payments)
    annual_dividend = ttm_dividend(dividend_payments)

    appreciation_rate = appreciation_rate or 0.0
    dividend_growth_rate = dividend_growth_rate or 0.0

    frequency = (ticker_row.get("payout_frequency") or "quarterly").lower()
    payout_months = set(_PAYOUT_MONTHS.get(frequency, _PAYOUT_MONTHS["quarterly"]))
    payouts_per_year = _PAYOUTS_PER_YEAR.get(frequency, 4)

    monthly_price_growth = (1 + appreciation_rate) ** (1 / 12) - 1
    monthly_div_growth = (1 + dividend_growth_rate) ** (1 / 12) - 1

    today = date.today()
    target = _parse_date(as_of_date)
    n_months = max(0, (target.year - today.year) * 12 + (target.month - today.month))

    price = current_price
    div_per_share = annual_dividend / payouts_per_year if payouts_per_year else 0.0
    shares = holding["shares"]
    cash_dividends_received = 0.0
    reinvest = bool(holding["dividend_reinvest"])
    continue_buying = bool(holding["continue_buying"])
    monthly_buy_amount = holding.get("monthly_buy_amount") or 0.0

    for m in range(1, n_months + 1):
        price *= 1 + monthly_price_growth
        month_of_year = ((today.month - 1 + m) % 12) + 1

        if month_of_year in payout_months:
            div_per_share *= (1 + monthly_div_growth) ** max(1, 12 // payouts_per_year)
            dividend_cash = shares * div_per_share
            if reinvest:
                shares += dividend_cash / price
            else:
                cash_dividends_received += dividend_cash

        if continue_buying and monthly_buy_amount:
            shares += monthly_buy_amount / price

    return {
        "holding_id": holding["id"],
        "account_id": holding["account_id"],
        "ticker": holding["ticker"],
        "current_shares": _round(holding["shares"], 3),
        "current_value": _round(holding["shares"] * current_price),
        "projected_shares": _round(shares, 3),
        "projected_price": _round(price),
        "projected_value": _round(shares * price),
        "projected_annual_dividend_income": _round(shares * div_per_share * payouts_per_year),
        "projected_monthly_dividend_income": _round(shares * div_per_share * payouts_per_year / 12),
        "cash_dividends_received": _round(cash_dividends_received),
    }


def project_portfolio(holdings_with_data, as_of_date):
    """holdings_with_data: list of (holding, ticker_row, price_history, dividend_payments)."""
    results = [
        project_holding(h, t, ph, dp, as_of_date) for h, t, ph, dp in holdings_with_data
    ]
    totals = {
        "current_value": _round(sum(r["current_value"] for r in results)),
        "projected_value": _round(sum(r["projected_value"] for r in results)),
        "projected_annual_dividend_income": _round(sum(r["projected_annual_dividend_income"] for r in results)),
        "projected_monthly_dividend_income": _round(sum(r["projected_monthly_dividend_income"] for r in results)),
    }
    return {"as_of_date": as_of_date, "holdings": results, "totals": totals}


def _round(value, digits=2):
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return None
    return round(value, digits)
