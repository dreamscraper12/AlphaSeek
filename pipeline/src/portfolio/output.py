"""Writers for data/generated/*.json — the only place a Decimal becomes a
float and a date becomes a string, since JSON has neither natively. See
CLAUDE.md section 10 for the full set of outputs."""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

from portfolio.attribution import Contribution, cumulative_contribution
from portfolio.benchmark import ShadowPoint
from portfolio.cost_basis import CostBasis
from portfolio.engine import NavPoint
from portfolio.ledger import Ledger
from portfolio.metrics import (
    Drawdown,
    IndexPoint,
    annualised_return,
    annualised_volatility,
    beta,
    correlation,
    current_drawdown,
    excess_return,
    max_drawdown,
    period_returns,
    returns_from_index,
)
from portfolio.valuation import DailyValuation, InstrumentValuation


def nav_daily_json(series: list[NavPoint]) -> list[dict]:
    return [
        {"date": p.date.isoformat(), "nav": float(p.nav_aud), "index": float(p.index)}
        for p in series
    ]


def benchmark_daily_json(shadow_series: list[ShadowPoint], benchmark_series: list[IndexPoint]) -> list[dict]:
    benchmark_index_by_date = {p.date: p.index for p in benchmark_series}
    return [
        {
            "date": p.date.isoformat(),
            "nav": float(p.value_aud),
            "index": float(benchmark_index_by_date[p.date]),
        }
        for p in shadow_series
    ]


def _optional_float(value: Decimal | None) -> float | None:
    return float(value) if value is not None else None


def _drawdown_json(drawdown: Drawdown | None) -> dict | None:
    if drawdown is None:
        return None
    return {
        "peak_date": drawdown.peak_date.isoformat(),
        "trough_date": drawdown.trough_date.isoformat(),
        "drawdown": _optional_float(drawdown.drawdown),
    }


def _side_metrics_json(series: list[IndexPoint], period_return_values: dict[str, Decimal | None]) -> dict:
    daily_returns = returns_from_index(series)
    return {
        "returns": {k: _optional_float(v) for k, v in period_return_values.items()},
        "annualised_return": _optional_float(annualised_return(series)),
        "annualised_volatility": _optional_float(annualised_volatility(daily_returns)),
        "max_drawdown": _drawdown_json(max_drawdown(series)),
        "current_drawdown": _optional_float(current_drawdown(series)),
    }


def metrics_json(portfolio_series: list[IndexPoint], benchmark_series: list[IndexPoint]) -> dict:
    if not portfolio_series or not benchmark_series:
        return {"portfolio": None, "benchmark": None}

    portfolio_periods = period_returns(portfolio_series)
    benchmark_periods = period_returns(benchmark_series)

    portfolio = _side_metrics_json(portfolio_series, portfolio_periods)
    benchmark = _side_metrics_json(benchmark_series, benchmark_periods)

    portfolio_returns = returns_from_index(portfolio_series)
    benchmark_returns = returns_from_index(benchmark_series)
    portfolio["beta"] = _optional_float(beta(portfolio_returns, benchmark_returns))
    portfolio["correlation"] = _optional_float(correlation(portfolio_returns, benchmark_returns))
    portfolio["excess_return"] = _optional_float(
        excess_return(portfolio_periods["since_inception"], benchmark_periods["since_inception"])
    )

    return {"portfolio": portfolio, "benchmark": benchmark}


def status_json(
    series: list[NavPoint],
    inception_deposit_aud: Decimal | None = None,
    cost_basis: dict[str, CostBasis] | None = None,
) -> dict:
    """Reflects the latest valuation only — a current-state snapshot, not a
    historical log of every warning ever raised. Cash by currency and the
    inception deposit live here rather than in files of their own, since
    they're the same kind of "as of the last valuation" fact as everything
    else in this file. The deposit is here so the site's headline sentence
    reads it from the ledger instead of hardcoding a figure (ground rule 1).

    `totals` carries the footer of the open positions table on /portfolio:
    holdings (value, weight, unrealised P&L and return on cost), cash and
    the whole portfolio in AUD, so the page shows sums
    computed here in Decimal rather than adding floats itself."""
    deposit = _optional_float(inception_deposit_aud)
    if not series:
        return {
            "last_valuation_date": None,
            "inception_date": None,
            "inception_deposit": deposit,
            "stale_prices": [],
            "warnings": [],
            "cash_by_currency": {},
            "totals": None,
        }
    latest = series[-1]
    stale_prices = sorted(
        iv.instrument_id for iv in latest.valuation.positions if iv.stale_business_days > 0
    )
    return {
        "last_valuation_date": latest.date.isoformat(),
        "inception_date": series[0].date.isoformat(),
        "inception_deposit": deposit,
        "stale_prices": stale_prices,
        "warnings": latest.valuation.warnings,
        "cash_by_currency": {k: float(v) for k, v in latest.valuation.cash_by_currency.items()},
        "totals": _totals_json(latest.valuation, cost_basis or {}),
    }


def _totals_json(valuation: DailyValuation, cost_basis: dict[str, CostBasis]) -> dict:
    holdings_value = sum((p.market_value_aud for p in valuation.positions), Decimal(0))
    pnls = [_unrealised_pnl(p, cost_basis.get(p.instrument_id, CostBasis())) for p in valuation.positions]
    # Only a sum when every open position has one, so a partial total never
    # passes for the whole.
    pnl_total = sum(pnls, Decimal(0)) if pnls and all(x is not None for x in pnls) else None
    # The return on what the open positions cost: total P&L over total cost.
    # Only for an all-long book: a written option's "cost" is premium
    # received, and netting it against purchases gives a ratio that means
    # nothing.
    cost_total = sum(
        (cost_basis[p.instrument_id].average_cost_aud * p.quantity for p in valuation.positions
         if p.instrument_id in cost_basis),
        Decimal(0),
    )
    all_long = all(p.quantity > 0 for p in valuation.positions)
    nav = valuation.nav_aud
    return {
        "holdings_value": float(holdings_value),
        "holdings_weight": float(holdings_value / nav) if nav else None,
        "holdings_unrealised_pnl": _optional_float(pnl_total),
        "holdings_return": float(pnl_total / cost_total)
        if pnl_total is not None and all_long and cost_total > 0
        else None,
        # Realised P&L of every fully closed position: the closed positions
        # table's total row.
        "closed_realised_pnl": float(
            sum((b.realised_pnl_aud for b in cost_basis.values() if b.quantity == 0), Decimal(0))
        ),
        "cash_value": float(valuation.cash_aud),
        "cash_weight": float(valuation.cash_aud / nav) if nav else None,
        "nav": float(nav),
    }


def _unrealised_pnl(p: InstrumentValuation, basis: CostBasis) -> Decimal | None:
    # Market value less cost basis, both in AUD, so it includes FX moves just
    # as `return` does. Signed quantity keeps it right for short options:
    # average cost there is premium received.
    if not basis.average_cost_aud:
        return None
    return p.market_value_aud - basis.average_cost_aud * p.quantity


def trades_json(ledger: Ledger) -> list[dict]:
    """Newest first, per CLAUDE.md section 13 (/journal)."""
    instruments_by_id = {i.instrument_id: i for i in ledger.instruments}
    return [
        {
            "trade_id": t.trade_id,
            "executed_at": t.executed_at.isoformat(),
            "instrument_id": t.instrument_id,
            "side": t.side,
            "quantity": float(t.quantity),
            "price": float(t.price),
            "currency": instruments_by_id[t.instrument_id].currency,
            "note_slug": t.note_slug,
        }
        for t in sorted(ledger.trades, key=lambda t: t.executed_at, reverse=True)
    ]


def _latest_note_slug(ledger: Ledger, instrument_id: str) -> str | None:
    trades = sorted(
        (t for t in ledger.trades if t.instrument_id == instrument_id and t.note_slug),
        key=lambda t: t.executed_at,
    )
    return trades[-1].note_slug if trades else None


def holdings_json(
    ledger: Ledger,
    latest_valuation_nav_aud: Decimal,
    positions: list[InstrumentValuation],
    cost_basis: dict[str, CostBasis],
    attribution_rows: list[Contribution],
) -> list[dict]:
    """`positions` is the latest day's DailyValuation.positions. Every
    figure is in AUD: `price` here is the per-unit AUD value implied by
    that day's market value, not the local-currency price shown elsewhere,
    so it lines up directly with `average_cost` for a simple return
    calculation, without a separate currency field. `market_value` is the
    position's AUD value (quantity x price, signed, so a written option is
    negative)."""
    instruments_by_id = {i.instrument_id: i for i in ledger.instruments}
    rows = []
    for p in positions:
        basis = cost_basis.get(p.instrument_id, CostBasis())
        price_aud = p.market_value_aud / p.quantity
        rows.append(
            {
                "instrument_id": p.instrument_id,
                "type": instruments_by_id[p.instrument_id].type,
                "quantity": float(p.quantity),
                "market_value": float(p.market_value_aud),
                "weight": float(p.market_value_aud / latest_valuation_nav_aud),
                "average_cost": _optional_float(basis.average_cost_aud),
                "price": float(price_aud),
                "price_as_of": p.price_as_of.isoformat(),
                "return": _optional_float(price_aud / basis.average_cost_aud - 1)
                if basis.average_cost_aud
                else None,
                "unrealised_pnl": _optional_float(_unrealised_pnl(p, basis)),
                "contribution": float(cumulative_contribution(attribution_rows, p.instrument_id)),
                "note_slug": _latest_note_slug(ledger, p.instrument_id),
            }
        )
    return rows


def closed_positions_json(ledger: Ledger, cost_basis: dict[str, CostBasis]) -> list[dict]:
    """Instruments that were traded but are fully closed as of the build's
    valuation date (CLAUDE.md section 13: closed positions stay on the site
    permanently, with realised P&L), most recently closed first.

    Every figure is in AUD and covers all of the instrument's round trips:
    `quantity` is the units closed, `average_cost` and `average_exit` are per
    unit, and `return` is realised P&L over cost. A written option's "cost"
    is premium received, so its return is left null rather than give a
    ratio that reads like a long position's."""
    instruments_by_id = {i.instrument_id: i for i in ledger.instruments}
    rows = []
    for instrument_id, basis in cost_basis.items():
        if basis.quantity != 0:
            continue
        closed = basis.closed_quantity
        rows.append(
            {
                "instrument_id": instrument_id,
                "type": instruments_by_id[instrument_id].type,
                "opened": basis.first_traded_on.isoformat() if basis.first_traded_on else None,
                "closed": basis.last_closed_on.isoformat() if basis.last_closed_on else None,
                "quantity": float(closed),
                "average_cost": float(basis.closed_cost_aud / closed) if closed else None,
                "average_exit": float(basis.closed_proceeds_aud / closed) if closed else None,
                "realised_pnl": float(basis.realised_pnl_aud),
                "return": float(basis.realised_pnl_aud / basis.closed_cost_aud)
                if basis.closed_cost_aud > 0 and not basis.closed_any_short
                else None,
                "note_slug": _latest_note_slug(ledger, instrument_id),
            }
        )
    return sorted(rows, key=lambda r: r["closed"] or "", reverse=True)


def attribution_json(rows: list[Contribution]) -> list[dict]:
    return [
        {"date": r.date.isoformat(), "instrument_id": r.instrument_id, "contribution": float(r.contribution)}
        for r in rows
    ]


def write_json(path: Path, data: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
