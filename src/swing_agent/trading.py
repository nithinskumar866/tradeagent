"""Logging the user's own trades (used by the CLI and the dashboard). Never talks to a broker."""

from __future__ import annotations

import math
import sqlite3
from dataclasses import dataclass, field
from datetime import date

import pandas as pd

from . import db
from .config import Config
from .costs import buy_charges, sell_charges
from .fmt import inr
from .portfolio import Portfolio, PortfolioError, build_portfolio


class TradeError(Exception):
    """Raised for an invalid trade entry."""


def _portfolio(conn: sqlite3.Connection, cfg: Config) -> Portfolio:
    """The current portfolio; a broken trade log becomes a TradeError with a way out."""
    try:
        return build_portfolio(db.get_trades(conn), cfg.account.capital)
    except PortfolioError as err:
        raise TradeError(f"The trade log is inconsistent ({err}). Fix it first by deleting the wrong trade "
                         "on the dashboard's My positions page (Trade log) or with `swing.py trade delete`.") from err


def _simulate(conn: sqlite3.Connection, cfg: Config, add: dict | None = None,
              drop_id: int | None = None) -> Portfolio:
    """Portfolio as it would be with one trade added or removed. Raises PortfolioError if that breaks it."""
    trades = db.get_trades(conn)
    if drop_id is not None:
        trades = trades[trades["id"] != drop_id]
    if add is not None:
        row = {c: None for c in trades.columns}
        row.update(add)
        row["id"] = int(trades["id"].max()) + 1 if not trades.empty else 1
        trades = pd.concat([trades, pd.DataFrame([row])], ignore_index=True)
    return build_portfolio(trades, cfg.account.capital)


def _closed_pnl(pf: Portfolio) -> dict[int, float]:
    """Realised P&L per SELL trade id."""
    out: dict[int, float] = {}
    for c in pf.closed:
        out[c.sell_trade_id] = out.get(c.sell_trade_id, 0.0) + c.pnl_net
    return out


def _check_date(d: date) -> None:
    if d > date.today():
        raise TradeError(f"The date {d} is in the future.")


def _last_close(conn: sqlite3.Connection, symbol: str) -> tuple[date, float] | None:
    row = conn.execute("SELECT date, close FROM prices WHERE symbol = ? ORDER BY date DESC LIMIT 1",
                       (symbol,)).fetchone()
    return (date.fromisoformat(row[0]), float(row[1])) if row else None


@dataclass
class TradeLogged:
    """Result of logging a trade."""

    trade_id: int
    messages: list[str] = field(default_factory=list)


def log_buy(
    conn: sqlite3.Connection,
    cfg: Config,
    symbol: str,
    price: float,
    qty: int,
    trade_date: date | None = None,
    stop: float | None = None,
    target: float | None = None,
    fees: float | None = None,
    note: str | None = None,
    signal_id: int | None = None,
) -> TradeLogged:
    """Record a BUY. Stop/target default to the latest signal for the symbol; the target is
    re-based on the actual fill (fill + target_r × (fill − stop)).

    Buying more of a stock you already hold keeps one stop and one target for the whole position:
    the position's current ones, unless you give new ones (which then apply to every open lot)."""
    symbol = symbol.strip().upper()
    if not symbol:
        raise TradeError("Enter a symbol.")
    if price <= 0 or qty <= 0:
        raise TradeError("Price and quantity must be positive.")
    if fees is not None and fees < 0:
        raise TradeError("Charges can't be negative.")
    d = trade_date or date.today()
    _check_date(d)
    if _last_close(conn, symbol) is None:
        raise TradeError(f"No price data for {symbol}, so its exits can't be checked. Check the symbol, "
                         "or analyze it first (Analyze page or `swing.py analyze`), which downloads its prices.")
    msgs: list[str] = []
    known = set(db.get_symbols(conn, active_only=False)["symbol"])
    if symbol not in known:
        msgs.append(f"Note: {symbol} is not in the watchlist; exit checks need its price data.")

    pf = _portfolio(conn, cfg)
    pos = pf.positions.get(symbol)
    explicit_stop, explicit_target = stop is not None, target is not None
    if stop is None and pos is not None and pos.stop is not None:
        stop = pos.stop
        msgs.append(f"Using the position's current stop {inr(stop)}.")
    if stop is None:
        sig = db.latest_signal(conn, symbol)
        if sig is not None:
            stop = float(sig["stop"])
            signal_id = signal_id if signal_id is not None else int(sig["id"])
            msgs.append(f"Using stop {inr(stop)} from signal #{int(sig['id'])} ({sig['run_date']}).")
    if stop is None:
        raise TradeError(f"No signal found for {symbol}; give the stop-loss with --stop.")
    if stop <= 0:
        raise TradeError("The stop-loss must be more than 0.")
    if stop >= price:
        raise TradeError(f"Stop {stop} must be below the buy price {price}.")
    if target is None and pos is not None and pos.target is not None and not explicit_stop:
        target = pos.target
    if target is None:
        target = price + cfg.stops_targets.target_r * (price - stop)
        msgs.append(f"Target set to {inr(target)} ({cfg.stops_targets.target_r:g}R from your fill).")
    if target <= price:
        raise TradeError(f"Target {target} must be above the buy price {price}.")
    if fees is None:
        fees = buy_charges(price, qty, cfg.costs).total
        msgs.append(f"Estimated buy charges {inr(fees)} (override with --fees).")

    # A buy dated before an existing sell would be FIFO-matched to that sell and change closed trades.
    try:
        after = _simulate(conn, cfg, add=dict(symbol=symbol, side="BUY", date=str(d), price=price, qty=qty,
                                              fees=fees, stop=stop, target=target, stop_initial=stop))
    except PortfolioError as err:
        raise TradeError(str(err)) from err
    before_pnl, after_pnl = _closed_pnl(pf), _closed_pnl(after)
    if any(abs(after_pnl.get(k, 0.0) - v) > 0.005 for k, v in before_pnl.items()):
        raise TradeError(f"A buy of {symbol} dated {d} would change trades you already closed, because a "
                         "later sale would be matched to it. Delete those sales first, then enter the trades "
                         "in date order.")

    if price * qty + fees > pf.available_cash + 1e-6:
        msgs.append(f"Warning: this uses more than the available cash ({inr(pf.available_cash, 0)}).")
    if pos is None:
        a = cfg.account
        if len(pf.positions) >= a.max_open_positions:
            msgs.append(f"Warning: you already have {len(pf.positions)} open positions "
                        f"(the rules allow {a.max_open_positions}).")
        sectors = dict(zip(db.get_symbols(conn, active_only=False)["symbol"],
                           db.get_symbols(conn, active_only=False)["sector"]))
        sec = sectors.get(symbol, "Unknown")
        n = pf.sector_counts(sectors).get(sec, 0)
        if sec != "Unknown" and n >= a.max_per_sector:
            msgs.append(f"Warning: you already hold {n} {sec} stock(s) (the rules allow {a.max_per_sector}).")

    tid = db.insert_trade(conn, symbol, "BUY", d, price, qty, fees,
                          stop=stop, target=target, signal_id=signal_id, note=note)
    if pos is not None:   # one stop and one target for the whole position
        ids = [l.trade_id for l in pos.lots]
        changed = []
        if explicit_stop and any(l.stop != stop for l in pos.lots):
            db.update_stop(conn, ids, stop)
            changed.append(f"stop {inr(stop)}")
        if (explicit_stop or explicit_target) and any(l.target != target for l in pos.lots):
            with db.transaction(conn):
                conn.executemany("UPDATE trades SET target = ? WHERE id = ? AND side = 'BUY'",
                                 [(target, i) for i in ids])
            changed.append(f"target {inr(target)}")
        if changed:
            msgs.append(f"The whole {symbol} position now uses {' and '.join(changed)}.")
    return TradeLogged(tid, msgs)


def log_sell(
    conn: sqlite3.Connection,
    cfg: Config,
    symbol: str,
    price: float,
    qty: int,
    trade_date: date | None = None,
    fees: float | None = None,
    note: str | None = None,
) -> TradeLogged:
    """Record a SELL (partial sells allowed; matched FIFO against open buys)."""
    symbol = symbol.strip().upper()
    if price <= 0 or qty <= 0:
        raise TradeError("Price and quantity must be positive.")
    if fees is not None and fees < 0:
        raise TradeError("Charges can't be negative.")
    pf = _portfolio(conn, cfg)
    pos = pf.positions.get(symbol)
    held = pos.qty if pos else 0
    if qty > held:
        raise TradeError(f"You hold {held} {symbol}; can't sell {qty}.")
    d = trade_date or date.today()
    _check_date(d)
    if pos and d < pos.entry_date:
        raise TradeError(f"Sell date {d} is before the buy date {pos.entry_date}.")
    msgs: list[str] = []
    if fees is None:
        fees = sell_charges(price, qty, cfg.costs).total
        msgs.append(f"Estimated sell charges {inr(fees)} (override with --fees).")
    # Check against what was held ON that date (later buys can't be sold earlier), before saving.
    try:
        _simulate(conn, cfg, add=dict(symbol=symbol, side="SELL", date=str(d), price=price, qty=qty, fees=fees))
    except PortfolioError:
        on_date = sum(l.qty for l in pos.lots if l.date <= d) if pos else 0
        raise TradeError(f"On {d} you held only {on_date} {symbol} (later buys can't be sold before they "
                         f"were bought); can't sell {qty}.") from None
    tid = db.insert_trade(conn, symbol, "SELL", d, price, qty, fees, note=note)
    after = build_portfolio(db.get_trades(conn), cfg.account.capital)
    pnl = sum(c.pnl_net for c in after.closed if c.sell_trade_id == tid)
    msgs.append(f"Realised P&L on this sale: {inr(pnl)} after charges.")
    return TradeLogged(tid, msgs)


def move_stop(conn: sqlite3.Connection, cfg: Config, symbol: str, new_stop: float) -> list[str]:
    """Update the current stop of an open position (R stays based on the original stop).

    The new stop must be below the latest close and the target, and not below the stop you started with
    (moving a stop down only adds risk)."""
    symbol = symbol.strip().upper()
    pf = _portfolio(conn, cfg)
    pos = pf.positions.get(symbol)
    if pos is None:
        raise TradeError(f"No open position in {symbol}.")
    if new_stop <= 0:
        raise TradeError("Stop must be positive.")
    if pos.stop_initial is not None and new_stop < pos.stop_initial - 1e-9:
        raise TradeError(f"{inr(new_stop)} is below the stop you started with ({inr(pos.stop_initial)}); "
                         "moving a stop down only adds risk.")
    if pos.target is not None and new_stop >= pos.target:
        raise TradeError(f"{inr(new_stop)} is at or above the target ({inr(pos.target)}).")
    last = _last_close(conn, symbol)
    if last is not None and new_stop >= last[1]:
        raise TradeError(f"{inr(new_stop)} is at or above the latest close ({inr(last[1])} on {last[0]}); "
                         "that would be an immediate stop-out. Sell instead if you want out.")
    old = pos.stop
    db.update_stop(conn, [l.trade_id for l in pos.lots], new_stop)
    return [f"{symbol}: stop moved from {inr(old)} to {inr(new_stop)}."]


def cash_to_starting_capital(conn: sqlite3.Connection, cash_in_hand: float) -> float:
    """The starting capital that leaves ``cash_in_hand`` free today, given the trade log.

    config.yaml stores the starting capital (the trade log is replayed from it), so cash in hand
    = starting capital + realised P&L - money in open positions, and this is that sum solved
    for the starting capital.
    """
    try:
        cash = float(cash_in_hand)
    except (TypeError, ValueError):
        raise TradeError(f"Cash in hand must be a number (got {cash_in_hand!r}).") from None
    if not math.isfinite(cash) or cash < 0:
        raise TradeError(f"Cash in hand must be ₹0 or more (got {cash_in_hand!r}).")
    pf = build_portfolio(db.get_trades(conn), 0.0)
    start = round(cash + pf.invested - pf.realised_pnl, 2)
    if start <= 0:
        raise TradeError(f"With your realised P&L of {inr(pf.realised_pnl, 0)}, cash in hand must be more than "
                         f"{inr(max(pf.realised_pnl - pf.invested, 0), 0)}.")
    return start


def set_cash_in_hand(conn: sqlite3.Connection, cash_in_hand: float, path=None) -> Config:
    """Save your cash in hand (money not in any open position): writes the matching starting capital."""
    from .config import set_capital

    return set_capital(cash_to_starting_capital(conn, cash_in_hand), path)


def delete_trade(conn: sqlite3.Connection, cfg: Config, trade_id: int) -> list[str]:
    """Delete one trade row (to fix a mistake), refusing if that would break the rest of the log."""
    row = conn.execute("SELECT id, symbol, side, date, qty FROM trades WHERE id = ?", (trade_id,)).fetchone()
    if row is None:
        raise TradeError(f"No trade #{trade_id}.")
    try:
        _simulate(conn, cfg, drop_id=trade_id)
    except PortfolioError:
        sells = [r[0] for r in conn.execute(
            "SELECT id FROM trades WHERE symbol = ? AND side = 'SELL' AND date >= ? ORDER BY date, id",
            (row[1], row[3]))]
        raise TradeError(f"Trade #{trade_id} ({row[2]} {row[4]} {row[1]} on {row[3]}) can't be deleted on its own: "
                         f"later sale(s) {', '.join('#' + str(i) for i in sells)} need it. "
                         "Delete those first.") from None
    db.delete_trade(conn, trade_id)
    return [f"Deleted trade #{trade_id} ({row[2]} {row[4]} {row[1]} on {row[3]})."]
