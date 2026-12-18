"""Swing Trading Agent: Streamlit dashboard.

Reads from the local database only. It downloads data solely through the explicit
"Update data now" button. Educational tool for personal use. Not investment advice.
"""

from __future__ import annotations

import json
import os
import sys
from datetime import date, datetime
from pathlib import Path

import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from plotly.subplots import make_subplots

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from swing_agent import DISCLAIMER, db  # noqa: E402
from swing_agent.config import DEFAULT_CONFIG_PATH, PROJECT_ROOT, ConfigError, load_config  # noqa: E402
from swing_agent.costs import round_trip_costs  # noqa: E402
from swing_agent.events import (EVENT_TYPES, EventError, add_event, check_results, delete_event,  # noqa: E402
                                get_events, import_events, results_dates_by_symbol)
from swing_agent.exit_manager import EXIT_NOW, MOVE_STOP, check_position  # noqa: E402
from swing_agent.fmt import inr  # noqa: E402
from swing_agent.market_filter import compute_regime_series, regime_at  # noqa: E402
from swing_agent.portfolio import PortfolioError, build_portfolio  # noqa: E402
from swing_agent.risk import NO_CASH, TOO_SMALL, position_size  # noqa: E402
from swing_agent.trading import TradeError, delete_trade, log_buy, log_sell, move_stop  # noqa: E402

# ---------------------------------------------------------------- palette (dataviz reference instance)
SERIES = ["#2a78d6", "#eb6834", "#1baf7a"]           # categorical slots 1–3 (validated all-pairs)
GOOD, CRITICAL, WARNING = "#0ca30c", "#d03b3b", "#fab219"
MUTED, GRID = "#8a8985", "rgba(128,128,128,0.18)"
REGIME_STYLE = {
    "BULLISH": ("success", "🟢"), "CAUTION": ("warning", "🟠"),
    "BEARISH": ("error", "🔴"), "FEAR": ("error", "🔴"),
}
REPORTS = Path(os.environ.get("SWING_AGENT_REPORTS") or PROJECT_ROOT / "reports")
PAGES = ["Today", "Analyze", "My positions", "Chart", "Backtest", "Journal", "Events", "Settings"]

st.set_page_config(page_title="Swing Agent", page_icon="📈", layout="wide")


def _load_secrets() -> None:
    """On Streamlit Cloud, settings come from the app's Secrets; copy them into the environment."""
    try:
        for key in ("SWING_AGENT_DATABASE_URL", "APP_PASSWORD"):
            if key in st.secrets and not os.environ.get(key):
                os.environ[key] = str(st.secrets[key])
    except Exception:  # no secrets file (running locally)
        pass


def _require_password() -> None:
    """Ask for APP_PASSWORD when one is set (always on the hosted app; usually unset locally)."""
    import hmac

    expected = os.environ.get("APP_PASSWORD")
    if not expected or st.session_state.get("signed_in"):
        return
    st.title("📈 Swing Agent")
    with st.form("sign_in"):
        given = st.text_input("Password", type="password")
        if st.form_submit_button("Sign in"):
            if hmac.compare_digest(given.encode(), expected.encode()):
                st.session_state["signed_in"] = True
                st.rerun()
            st.error("Wrong password.")
    st.stop()


_load_secrets()
_require_password()


# ---------------------------------------------------------------- data access

def conn():
    """A fresh connection per call (SQLite connections shouldn't cross Streamlit threads)."""
    return db.connect()


def db_stamp() -> float:
    """Changes whenever the database changes, used as a cache key."""
    if db.database_url():   # online database: a counter bumped by every committed write
        return float(db.data_version(conn()))
    path = Path(os.environ.get("SWING_AGENT_DB") or db.DEFAULT_DB_PATH)
    stamps = [p.stat().st_mtime for p in (path, Path(str(path) + "-wal")) if p.exists()]
    return max(stamps) if stamps else 0.0


@st.cache_data(show_spinner=False)
def cached_frames(symbols: tuple[str, ...], stamp: float, cfg_json: str):
    """Indicator/setup frames for some symbols + regime series (cached per DB change)."""
    from swing_agent.pipeline import load_market_data

    cfg = load_config()
    md = load_market_data(conn(), cfg, symbols=list(symbols))
    return md.frames, md.regime_series, md.meta


def get_cfg():
    try:
        return load_config(), None
    except ConfigError as err:
        return None, str(err)


def chart_layout(fig: go.Figure, height: int) -> go.Figure:
    fig.update_layout(height=height, margin=dict(l=10, r=10, t=30, b=10), hovermode="x unified",
                      legend=dict(orientation="h", yanchor="bottom", y=1.02, x=0),
                      plot_bgcolor="rgba(0,0,0,0)", paper_bgcolor="rgba(0,0,0,0)")
    fig.update_xaxes(showgrid=False, linecolor=GRID)
    fig.update_yaxes(gridcolor=GRID, zeroline=False)
    return fig


def money_cols(df: pd.DataFrame, cols: list[str], decimals: int = 2) -> pd.DataFrame:
    out = df.copy()
    for c in cols:
        out[c] = out[c].map(lambda x: inr(x, decimals) if pd.notna(x) else "–")
    return out


def done(*notices: tuple[str, str]) -> None:
    """After any write: drop cached data, reset the forms, show the messages after a fresh rerun.

    Rerunning matters: Streamlit draws the page top to bottom, so anything drawn above the button
    that saved would otherwise keep showing the old numbers until the next click."""
    st.cache_data.clear()
    st.session_state["form_gen"] = st.session_state.get("form_gen", 0) + 1
    st.session_state.setdefault("notices", []).extend(notices)
    st.rerun()


def form_gen() -> str:
    """Changes after every save and each new day, so forms start fresh: no stale values or dates,
    no double submits."""
    return f"{st.session_state.get('form_gen', 0)}_{date.today():%Y%m%d}"


# ---------------------------------------------------------------- sidebar

cfg, cfg_err = get_cfg()
with st.sidebar:
    st.title("📈 Swing Agent")
    page = st.radio("Page", PAGES, key="page", label_visibility="collapsed")
    st.divider()
    if cfg is not None:
        if st.button("Update data now", help="Download new prices, then scan and save today's report",
                     width="stretch"):
            from swing_agent.pipeline import daily

            with st.spinner("Downloading prices and scanning…"):
                try:
                    res = daily(conn(), cfg, do_update=True, persist=True)
                    notes = [("success", f"Done. Data as of {res.run_date}.")]
                    if res.update and res.update.offline:
                        notes.append(("warning", "Every download failed (no internet?). Used cached data."))
                    notes += [("warning", w) for w in getattr(res, "warnings", []) or []]
                    done(*notes)
                except Exception as err:  # show, don't crash the app
                    st.error(f"Run failed: {err}")
        if st.button("Re-scan (no download)", width="stretch"):
            from swing_agent.pipeline import daily

            with st.spinner("Scanning…"):
                try:
                    res = daily(conn(), cfg, do_update=False, persist=True)
                    done(("success", f"Scan saved for {res.run_date}."),
                         *[("warning", w) for w in getattr(res, "warnings", []) or []])
                except Exception as err:
                    st.error(f"Scan failed: {err}")
    st.divider()
    st.caption(DISCLAIMER)

for kind, text in st.session_state.pop("notices", []):
    getattr(st, kind)(text)

if cfg is None:
    st.error(cfg_err)
    if page == "Settings":   # still let the capital be fixed here
        from swing_agent.config import set_capital

        with st.form("capital_fix"):
            amount = st.number_input("Starting capital (₹)", min_value=0.01, value=10000.0, step=1000.0, format="%.0f")
            if st.form_submit_button("Save capital"):
                try:
                    set_capital(amount)
                    done(("success", "Saved. Reloaded config.yaml."))
                except ConfigError as err:
                    st.error(str(err))
        st.caption(f"Other problems: edit {DEFAULT_CONFIG_PATH} in a text editor, then reload this page.")
    st.stop()


# ---------------------------------------------------------------- shared pieces

def latest_run() -> dict | None:
    row = conn().execute("SELECT * FROM runs WHERE status='OK' ORDER BY run_date DESC LIMIT 1").fetchone()
    return dict(row) if row else None


def cash_warning(pf) -> None:
    """Negative cash can only come from a config.yaml edited by hand."""
    if pf.available_cash < -0.5:
        st.error("Cash in hand is negative: config.yaml was edited by hand. Set your cash in hand on "
                 "Settings → Your capital.")


def load_portfolio():
    """The live portfolio, or None after showing why the trade log can't be read."""
    try:
        return build_portfolio(db.get_trades(conn()), cfg.account.capital)
    except PortfolioError as err:
        st.error(f"The trade log is inconsistent: {err}. Fix it on My positions → Trade log.")
        return None


def position_statuses(pf):
    """Live exit check of every open position (the same for Today and My positions)."""
    if not pf.positions:
        return [], None
    frames, regime, _ = cached_frames(tuple(sorted(pf.positions)), db_stamp(), cfg.model_dump_json())
    asof = regime.index[-1].date()
    state = regime_at(regime, asof, cfg)
    results = results_dates_by_symbol(conn())
    return [(check_position(pos, frames.get(sym), asof, cfg, results.get(sym), state), pos)
            for sym, pos in sorted(pf.positions.items())], state


def regime_banner(run_date: str | None) -> None:
    c = conn()
    idx = db.get_prices(c, cfg.data.index_symbol)
    if idx.empty:
        st.info("No market data yet. Run `python swing.py init` in a terminal (first download takes about a minute).")
        st.stop()
    series = compute_regime_series(idx, db.get_prices(c, cfg.data.vix_symbol), cfg)
    state = regime_at(series, run_date or idx.index[-1], cfg)
    kind, icon = REGIME_STYLE.get(state.regime, ("info", ""))
    getattr(st, kind)(f"{icon} **Market: {state.regime}** (data {state.date}). {state.description}")
    latest = idx.index[-1].date()
    if run_date and date.fromisoformat(run_date) < latest:
        st.warning(f"Prices go up to {latest} but the last saved scan is for {run_date}. "
                   "Click **Re-scan** in the sidebar.")


def buy_form(prefill: dict | None, key: str) -> None:
    p = prefill or {}
    # Widgets keep their own value once keyed, so the key carries the prefilled values and the
    # form generation: a new plan, or a save, gives fresh widgets instead of stale ones.
    sfx = (f"{key}_{form_gen()}_{p.get('signal_id', 'manual')}_{p.get('symbol', '')}_{p.get('qty', '')}_"
           f"{p.get('price', '')}_{p.get('stop', '')}")
    with st.form(f"buy_{sfx}"):
        st.markdown(f"**Log a buy**" + (f" (from signal #{p['signal_id']})" if p.get("signal_id") else ""))
        c1, c2, c3 = st.columns(3)
        sym = c1.text_input("Symbol", value=p.get("symbol", ""), key=f"bsym_{sfx}")
        price = c2.number_input("Fill price", min_value=0.0, value=float(p.get("price", 0.0)), step=0.05,
                                key=f"bpx_{sfx}")
        qty = c3.number_input("Quantity", min_value=0, value=int(p.get("qty", 0) or 0), step=1, key=f"bq_{sfx}")
        c4, c5, c6 = st.columns(3)
        stop = c4.number_input("Stop-loss", min_value=0.0, value=float(p.get("stop", 0.0)), step=0.05,
                               key=f"bst_{sfx}")
        target = c5.number_input("Target (0 = 2R from fill)", min_value=0.0, value=0.0, step=0.05,
                                 key=f"btg_{sfx}")
        when = c6.date_input("Date", value=date.today(), max_value=date.today(), key=f"bd_{sfx}")
        fees = st.number_input("Actual charges (leave empty to estimate)", min_value=0.0, value=None, step=1.0,
                               placeholder="estimate", key=f"bf_{sfx}")
        if st.form_submit_button("Save buy"):
            try:
                res = log_buy(conn(), cfg, sym, price, int(qty), when, stop=stop or None,
                              target=target or None, fees=fees, signal_id=p.get("signal_id"))
                st.session_state.pop("prefill", None)
                done(("success", f"Logged BUY #{res.trade_id}. " + " ".join(m for m in res.messages
                                                                           if not m.startswith("Warning"))),
                     *[("warning", m) for m in res.messages if m.startswith("Warning")])
            except (TradeError, PortfolioError) as err:
                st.error(str(err))


# ---------------------------------------------------------------- pages

def page_today() -> None:
    st.header("Today")
    run = latest_run()
    regime_banner(run["run_date"] if run else None)
    if not run:
        st.info("No saved scan yet. Click **Update data now** (or run `python swing.py run`).")
        return
    rd = run["run_date"]
    c = conn()
    pf = load_portfolio()

    # Exit alerts are checked live against what you hold now (same as My positions).
    statuses, _ = position_statuses(pf) if pf else ([], None)
    alerts = [s for s, _ in statuses if s.alert]
    st.subheader(f"Exit alerts ({len(alerts)})")
    if not alerts:
        st.caption("No alerts.")
    for s in alerts:
        text = f"**{s.action}** · {s.alert.message} → {s.alert.suggested_action}"
        (st.error if s.action in EXIT_NOW else st.warning if s.action != "DATA" else st.info)(text)

    upcoming = get_events(c, start=date.today(), end=date.today() + pd.Timedelta(days=14))
    if not upcoming.empty:
        held = set(pf.positions) if pf else set()
        mine = upcoming[(upcoming["symbol"] == "ALL") | upcoming["symbol"].isin(held)]
        if not mine.empty:
            st.subheader("Coming up (next 14 days)")
            for e in mine.itertuples():
                st.caption(f"📅 {e.date} · {e.symbol} · {e.type}" + (f" · {e.note}" if e.note else ""))

    sig = db.read_sql(
        c, "SELECT s.*, y.name, y.sector FROM signals s LEFT JOIN symbols y ON y.symbol = s.symbol "
        "WHERE s.run_date = ? ORDER BY s.score DESC", [rd])

    # The signals were saved by the scan; check them against what changed since.
    stale: list[str] = []
    if pf is not None and not sig.empty:
        state = regime_at(compute_regime_series(db.get_prices(c, cfg.data.index_symbol),
                                                db.get_prices(c, cfg.data.vix_symbol), cfg), rd, cfg)
        mult = state.risk_multiplier if state.allows_entries else 1.0
        cash = pf.available_cash
        results = results_dates_by_symbol(c)
        bought = sorted(set(sig["symbol"]) & set(pf.positions))
        if bought:
            stale.append(f"you now hold {', '.join(bought)}")
        for r in sig[sig["status"] == "TAKE"].itertuples():
            if r.symbol in pf.positions:
                continue
            live = position_size(r.buy_zone_high, r.stop, pf.capital, cash, cfg, mult)
            if live.qty != int(r.qty or 0):
                stale.append(f"{r.symbol} would now be {live.qty} shares, not {int(r.qty or 0)}")
            cash -= live.qty * r.buy_zone_high
            rc = check_results(results.get(r.symbol), date.fromisoformat(rd))
            if not rc.unknown and rc.within(cfg.entry.avoid_results_within_days):
                stale.append(f"{r.symbol} now has results on {rc.next_date}")
        for r in sig[sig["status_note"].isin([TOO_SMALL, NO_CASH])].itertuples():
            if r.symbol in pf.positions:
                continue
            live = position_size(r.buy_zone_high, r.stop, pf.capital, cash, cfg, mult)
            if live.qty:
                stale.append(f"{r.symbol} is no longer too small ({live.qty} shares now)")
    if stale:
        st.warning(f"These signals were saved by the scan of {rd}, and things changed since: "
                   + "; ".join(stale) + ". Click **Re-scan** in the sidebar to refresh them.")

    for status in ("TAKE", "WATCH"):
        part = sig[sig["status"] == status]
        st.subheader(f"{status} ({len(part)})")
        if part.empty:
            st.caption("None.")
            continue
        view = part[["symbol", "sector", "buy_zone_low", "buy_zone_high", "stop", "target", "qty",
                     "risk_amount", "rr", "score", "status_note"]].copy()
        view["est_costs"] = [round_trip_costs(r.buy_zone_high, r.target, int(r.qty or 0), cfg.costs)
                             if r.qty else None for r in part.itertuples()]
        view = money_cols(view, ["buy_zone_low", "buy_zone_high", "stop", "target", "risk_amount", "est_costs"])
        view["score"] = part["score"].round(1)
        view["rr"] = part["rr"].round(1)
        if pf is not None:
            view["status_note"] = [("held now" if r.symbol in pf.positions else r.status_note or "")
                                   for r in part.itertuples()]
        view = view.drop(columns=["sector"]).rename(columns={
            "symbol": "Symbol", "buy_zone_low": "Zone from", "buy_zone_high": "Zone to", "stop": "Stop",
            "target": "Target", "qty": "Qty", "risk_amount": "Risk", "rr": "R:R", "score": "Score",
            "est_costs": "Costs", "status_note": "Note"})
        st.dataframe(view, hide_index=True, width="stretch")
        for r in part.itertuples():
            with st.expander(f"{r.symbol} · {r.name or ''} · why and warnings"):
                if isinstance(r.explanation, str) and r.explanation:
                    st.info(r.explanation)
                    st.caption("Explained by your local AI model from the facts below. The rules decided; "
                               "the AI only explains.")
                for reason in json.loads(r.reasons_json or "[]"):
                    st.markdown(f"- {reason}")
                if isinstance(r.target_eta, str) and r.target_eta:
                    st.markdown(f"**Target date (estimate):** {r.target_eta}")
                warns = json.loads(r.warnings_json or "[]")
                if warns:
                    st.caption("Warnings: " + "; ".join(warns))
                if pf is not None and r.symbol in pf.positions:
                    st.caption("You hold this now.")
                elif status == "TAKE" and r.qty and st.button("Log this buy", key=f"logbuy_{r.id}"):
                    st.session_state["prefill"] = {"symbol": r.symbol, "price": r.buy_zone_high,
                                                   "qty": int(r.qty), "stop": r.stop, "signal_id": int(r.id)}
    st.divider()
    pre = st.session_state.get("prefill")
    if pre and pf is not None and pre["symbol"] in pf.positions:
        st.session_state.pop("prefill", None)
        pre = None
    buy_form(pre, "today")
    st.caption("Tip: also place a real stop-loss / GTT order with your broker. "
               "This tool only checks once a day after the close.")


def trade_log_editor() -> None:
    c = conn()
    with st.expander("Trade log (fix mistakes)"):
        trades = db.get_trades(c)
        if trades.empty:
            st.caption("No trades logged yet.")
            return
        st.dataframe(trades.drop(columns=["stop_initial"], errors="ignore"), hide_index=True, width="stretch")
        tid = st.selectbox("Delete trade id", trades["id"].tolist(), key=f"del_trade_{form_gen()}")
        if st.button("Delete this trade", type="secondary"):
            try:
                done(("success", " ".join(delete_trade(c, cfg, int(tid)))))
            except TradeError as err:
                st.error(str(err))


def page_positions() -> None:
    st.header("My positions")
    c = conn()
    pf = load_portfolio()
    if pf is None:
        trade_log_editor()   # still reachable, so the log can be repaired
        return
    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Total capital", inr(pf.capital, 0), help="Cash in hand + invested (what you paid, charges included)")
    m2.metric("Invested", inr(pf.invested, 0), help="What you paid for your open positions, charges included")
    m3.metric("Cash in hand", inr(pf.available_cash, 0), help="Free to buy with. Set it on Settings.")
    m4.metric("Realised P&L", inr(pf.realised_pnl, 0))
    cash_warning(pf)
    if not pf.positions:
        st.info("No open positions. Log a buy on the Today page.")
    else:
        statuses, _ = position_statuses(pf)
        rows = []
        for s, pos in statuses:
            rows.append({"symbol": s.symbol, "qty": s.qty, "entry": s.entry, "last": s.last_close,
                         "P&L (before charges)": s.pnl,
                         "P&L %": None if s.pnl_pct is None else round(s.pnl_pct, 2),
                         "R": None if s.r_now is None else round(s.r_now, 2), "stop": s.stop, "target": s.target,
                         "trading days held": s.days_held, "status": s.action})
        df = money_cols(pd.DataFrame(rows), ["entry", "last", "P&L (before charges)", "stop", "target"])
        st.dataframe(df, hide_index=True, width="stretch")
        st.caption("P&L here is price only; charges are counted when you sell (Journal and Capital include them).")
        for s, pos in statuses:
            if s.alert:
                (st.error if s.action in EXIT_NOW else st.warning)(
                    f"**{s.action}** · {s.alert.message} → {s.alert.suggested_action}")
            if s.action == MOVE_STOP and st.button(f"Confirm: move {s.symbol} stop to breakeven "
                                                    f"{inr(pos.avg_entry)}", key=f"be_{s.symbol}"):
                try:
                    done(("success", " ".join(move_stop(c, cfg, s.symbol, round(pos.avg_entry, 2)))))
                except TradeError as err:
                    st.error(str(err))
            for n in s.notes:
                st.caption(f"{s.symbol}: {n}")

        st.subheader("Log a sell")
        # The symbol is chosen outside the form so the price and quantity below follow it.
        sym = st.selectbox("Symbol to sell", sorted(pf.positions), key="sell_sym")
        last = next(s.last_close for s, p in statuses if p.symbol == sym) or 0.0
        k = f"{sym}_{form_gen()}"
        with st.form(f"sell_{k}"):
            c2, c3, c4 = st.columns(3)
            price = c2.number_input("Price", min_value=0.0, value=float(last), step=0.05, key=f"spx_{k}")
            qty = c3.number_input("Quantity", min_value=1, max_value=int(pf.positions[sym].qty),
                                  value=int(pf.positions[sym].qty), step=1, key=f"sq_{k}")
            when = c4.date_input("Date", value=date.today(), max_value=date.today(), key=f"sd_{k}")
            fees = st.number_input("Actual charges (leave empty to estimate)", min_value=0.0, value=None,
                                   placeholder="estimate", key=f"sf_{k}")
            if st.form_submit_button(f"Save sell of {sym}"):
                try:
                    res = log_sell(c, cfg, sym, price, int(qty), when, fees=fees)
                    done(("success", f"Logged SELL #{res.trade_id}. " + " ".join(res.messages)))
                except (TradeError, PortfolioError) as err:
                    st.error(str(err))
    st.caption("Place a real stop-loss / GTT order with your broker; this tool checks once a day.")

    trade_log_editor()
    with st.expander("Log a buy manually"):
        buy_form(None, "positions")


def price_chart(f: pd.DataFrame, levels: list[tuple[str, float | None, str]]) -> None:
    """Candles + EMA 20/50/200, volume and RSI panels, with optional horizontal price levels."""
    e = cfg.entry
    fig = make_subplots(rows=3, cols=1, shared_xaxes=True, row_heights=[0.62, 0.16, 0.22],
                        vertical_spacing=0.03)
    fig.add_trace(go.Candlestick(x=f.index, open=f["open"], high=f["high"], low=f["low"], close=f["close"],
                                 name="Price", increasing_line_color=GOOD, decreasing_line_color=CRITICAL,
                                 increasing_fillcolor=GOOD, decreasing_fillcolor=CRITICAL), row=1, col=1)
    for col, n, color in (("ema_s", e.ema_short, SERIES[0]), ("ema_m", e.ema_mid, SERIES[1]),
                          ("ema_l", e.ema_long, SERIES[2])):
        fig.add_trace(go.Scatter(x=f.index, y=f[col], name=f"EMA {n}", line=dict(color=color, width=2)),
                      row=1, col=1)
    up = f["close"] >= f["open"]
    fig.add_trace(go.Bar(x=f.index, y=f["volume"], name="Volume", showlegend=False,
                         marker_color=[GOOD if u else CRITICAL for u in up], opacity=0.5), row=2, col=1)
    fig.add_trace(go.Scatter(x=f.index, y=f["rsi"], name="RSI", showlegend=False,
                             line=dict(color=SERIES[0], width=2)), row=3, col=1)
    for lvl in (30, 70):
        fig.add_hline(y=lvl, line=dict(color=MUTED, width=1, dash="dot"), row=3, col=1)
    fig.add_hrect(y0=e.rsi_dip_min, y1=e.rsi_dip_max, fillcolor=SERIES[0], opacity=0.07, line_width=0,
                  row=3, col=1)
    for label, val, color in levels:
        if val:
            fig.add_hline(y=val, line=dict(color=color, width=1.5, dash="dash"), row=1, col=1,
                          annotation_text=f"{label} {inr(val)}", annotation_position="top left",
                          annotation_font_color=color)
    fig.update_layout(xaxis_rangeslider_visible=False)
    fig.update_yaxes(title_text="₹", row=1, col=1)
    fig.update_yaxes(title_text="Vol", row=2, col=1)
    fig.update_yaxes(title_text="RSI", range=[0, 100], row=3, col=1)
    fig.update_xaxes(rangebreaks=[dict(bounds=["sat", "mon"])])
    st.plotly_chart(chart_layout(fig, 720), width="stretch")


def page_analyze() -> None:
    from swing_agent.analyze import AnalyzeError, add_to_watchlist, analyze_symbol

    st.header("Analyze a stock")
    st.caption("Pick NSE or BSE and type a symbol. You get every buy rule as pass/fail with the numbers, a trade plan, and an "
               "approximate target date. Stocks outside your watchlist are downloaded when you click Analyze.")
    with st.form("analyze_form"):
        c0, c1 = st.columns([1, 3])
        c2, c3 = st.columns([3, 1])
        exch = c0.selectbox("Exchange", ["NSE", "BSE"],
                            index=["NSE", "BSE"].index(st.session_state.get("an_exch", "NSE")))
        text = c1.text_input("Symbol", value=st.session_state.get("an_sym", ""),
                             placeholder="e.g. TCS, RELIANCE, M&M (trading symbol, also for BSE)")
        whatif = c2.number_input("What if my cash in hand were (₹)", min_value=0.0, step=1000.0, format="%.0f",
                                 value=float(st.session_state.get("an_cap", 0.0)),
                                 help="Leave at 0 to use your saved cash in hand (Settings). "
                                      "This only changes this analysis, not your saved value.")
        c3.markdown("<div style='height:1.9rem'></div>", unsafe_allow_html=True)
        if c3.form_submit_button("Analyze", width="stretch") and text.strip():
            st.session_state["an_sym"] = text.strip()
            st.session_state["an_cap"] = whatif
            st.session_state["an_exch"] = exch
    sym = st.session_state.get("an_sym")
    cap = st.session_state.get("an_cap") or None
    if not sym:
        return
    with st.spinner(f"Analysing {sym}…"):
        try:
            a = analyze_symbol(conn(), cfg, sym, capital_override=cap,
                               exchange=st.session_state.get("an_exch", "NSE"))
        except AnalyzeError as err:
            st.error(str(err))
            return
    from swing_agent.analyze import exchange_of

    st.subheader(f"{a.symbol} [{exchange_of(a.symbol)}]" + (f" — {a.name}" if a.name else "") + f" ({a.sector})")
    st.caption(f"Data as of {a.asof} · close {inr(a.close)} · market {a.regime.regime}"
               + (" · downloaded just now" if a.downloaded else ""))
    if a.held:
        st.info(a.held)
    if a.is_setup and a.buy_block:
        st.warning(f"✅ **Buy setup by the rules**, but the daily scan would mark it WATCH: {a.buy_block}.")
    elif a.is_setup:
        st.success("✅ **Buy setup by the rules**: the same as a daily-scan signal.")
    else:
        failed = [c.rule for c in a.checks if not c.passed]
        st.warning("❌ **No buy setup today by the rules.** Failing: " + ", ".join(failed) + ".")
    st.dataframe(pd.DataFrame([{"": "✅" if c.passed else "❌", "Rule": c.rule, "Details": c.detail}
                               for c in a.checks]), hide_index=True, width="stretch")

    p = a.plan
    if p is not None:
        st.markdown("#### " + ("Trade plan (rules)" if p.kind == "SIGNAL"
                              else "Hypothetical plan: IF you bought at today's close (not a signal)"))
        if p.stop is None:
            st.caption(p.note)
        else:
            # rows of three so long ₹ values aren't cut off; no empty slots
            cells = [("Buy from", inr(p.buy_zone[0]), "next day only", False),
                     ("Buy up to", inr(p.buy_zone[1]), "skip if it opens above", False)] if p.buy_zone else [
                     ("Entry (today's close)", inr(p.entry), None, False)]
            cells += [("Stop-loss", inr(p.stop), f"-{p.stop_pct:.1f}%", True),
                      ("Target (2R)", inr(p.target), None, False),
                      ("Quantity", p.qty, f"needs {inr(p.qty * p.entry, 0)}", False),
                      ("₹ at risk", inr(p.risk_amount, 0), None, False)]
            cols = st.columns(3) + st.columns(3)
            for col, (label, value, delta, arrow) in zip(cols, cells):
                col.metric(label, value, delta, delta_color="off", delta_arrow="auto" if arrow else "off")
            (st.warning if cap else st.caption)(a.sizing)
            if p.qty_math:
                with st.expander("How the quantity was worked out", expanded=True):
                    st.markdown("\n".join(p.qty_math[:3]))   # the three limits (or a single 'no valid stop' line)
                    if len(p.qty_math) > 3:
                        st.markdown(p.qty_math[3])                 # the chosen quantity
                    if len(p.qty_math) > 4:
                        st.caption(p.qty_math[4])                  # why not all-in (only when smaller)
            if p.note:
                st.caption(p.note)
            if p.eta:
                st.markdown("#### Approximate target date")
                st.info(p.eta.text(p.target))
    for w in a.warnings:
        st.caption(f"⚠️ {w}")
    if not a.in_watchlist:
        st.caption(f"{a.symbol} is not in your watchlist, so the daily scan doesn't check it.")
        if st.button(f"Add {a.symbol} to the watchlist"):
            add_to_watchlist(conn(), cfg, a.symbol, a.name, a.sector)
            done(("success", f"Added {a.symbol} to the watchlist. The daily scan includes it from the next run."))
    if a.frame is not None:
        f = a.frame[a.frame.index >= a.frame.index[-1] - pd.DateOffset(years=5)]
        levels = [] if p is None or p.stop is None else [
            ("Entry" if p.kind == "HYPOTHETICAL" else "Buy zone top", p.buy_zone[1] if p.buy_zone else p.entry, MUTED),
            ("Stop", p.stop, CRITICAL), ("Target", p.target, GOOD)]
        price_chart(f, levels)
    if a.can_buy:
        buy_form({"symbol": a.symbol, "price": p.buy_zone[1], "qty": p.qty, "stop": p.stop}, f"an_{a.symbol}")


def page_chart() -> None:
    st.header("Chart")
    c = conn()
    syms = db.get_symbols(c)["symbol"].tolist()
    pf = load_portfolio()
    if pf is None:
        return
    syms = sorted(set(syms) | set(pf.positions))
    if not syms:
        st.info("No symbols yet.")
        return
    if st.session_state.get("chart_symbol") not in syms:
        # first TAKE signal of the latest successful scan, else the first held position, else the first symbol
        row = c.execute("SELECT symbol FROM signals WHERE run_date = ? AND status = 'TAKE' "
                        "ORDER BY score DESC LIMIT 1", [db.latest_ok_run_date(c)]).fetchone()
        default = row[0] if row else next(iter(sorted(pf.positions)), syms[0])
        st.session_state["chart_symbol"] = default if default in syms else syms[0]
    col1, col2 = st.columns([2, 1])
    sym = col1.selectbox("Symbol", syms, key="chart_symbol")   # keyed: your choice survives a Re-scan
    span = col2.radio("Range", ["6M", "1Y", "2Y", "5Y"], index=1, horizontal=True)
    frames, _, _ = cached_frames((sym,), db_stamp(), cfg.model_dump_json())
    f = frames.get(sym)
    if f is None or f.empty:
        st.warning("No price data for this symbol.")
        return
    months = {"6M": 6, "1Y": 12, "2Y": 24, "5Y": 60}[span]
    f = f[f.index >= f.index[-1] - pd.DateOffset(months=months)]

    levels = []
    pos = pf.positions.get(sym)
    if pos:
        levels = [("Entry", pos.avg_entry, MUTED), ("Stop", pos.stop, CRITICAL), ("Target", pos.target, GOOD)]
    else:
        s = db.latest_signal(c, sym)
        if s is not None:
            levels = [(f"Buy zone top ({s['run_date']})", s["buy_zone_high"], MUTED), ("Stop", s["stop"], CRITICAL),
                      ("Target", s["target"], GOOD)]
    price_chart(f, levels)
    e = cfg.entry
    last = f.iloc[-1]
    st.caption(f"{sym} · last close {inr(last['close'])} on {f.index[-1].date()} · RSI {last['rsi']:.0f} · "
               f"ATR {inr(last['atr'])} · shaded band = RSI dip zone {e.rsi_dip_min:g}–{e.rsi_dip_max:g}")


def _load_backtest(folder: Path):
    from swing_agent.metrics import period_metrics, split_periods

    eq = pd.read_csv(folder / "equity.csv", parse_dates=["date"]).set_index("date")
    tr = pd.read_csv(folder / "trades.csv")
    periods = {n: period_metrics(e, t) for n, (e, t) in split_periods(eq, tr, cfg.backtest.in_sample_end).items()}
    return eq, tr, periods


def page_backtest() -> None:
    from swing_agent.backtest import HONESTY_NOTES, METRIC_LABELS, backtest_from_cache, load_prices, write_outputs
    from swing_agent.metrics import drawdown, fmt_metric, yearly_returns

    st.header("Backtest")
    with st.expander("Run a new backtest", expanded=False):
        c1, c2 = st.columns(2)
        start = c1.date_input("Start", value=cfg.backtest.start_date)
        end = c2.date_input("End", value=date.today())
        if st.button("Run backtest"):
            with st.spinner("Simulating… (about 10 seconds)"):
                try:
                    res = backtest_from_cache(load_prices(conn(), cfg), cfg, start, end)
                    out = REPORTS / f"backtest_{datetime.now():%Y%m%d_%H%M%S}"
                    write_outputs(res, cfg, out)
                    st.session_state["bt_folder"] = out.name
                    st.success(f"Saved to {out}")
                except ValueError as err:
                    st.error(str(err))
    folders = sorted([p for p in REPORTS.glob("backtest_*") if (p / "equity.csv").exists()], reverse=True)
    if not folders:
        st.info("No backtests yet. Run one above or with `python swing.py backtest`.")
        return
    names = [p.name for p in folders]
    chosen = st.session_state.get("bt_folder")
    pick = st.selectbox("Backtest", names, index=names.index(chosen) if chosen in names else 0)
    eq, tr, periods = _load_backtest(REPORTS / pick)

    table = pd.DataFrame({n: [fmt_metric(k, periods[n].get(k)) for k, _ in METRIC_LABELS] for n in periods},
                         index=[label for _, label in METRIC_LABELS])
    st.dataframe(table, width="stretch", height=(len(table) + 1) * 35 + 3)

    fig = go.Figure()
    fig.add_trace(go.Scatter(x=eq.index, y=eq["equity"], name="Strategy", line=dict(color=SERIES[0], width=2)))
    fig.add_trace(go.Scatter(x=eq.index, y=eq["benchmark"], name="Nifty buy & hold",
                             line=dict(color=SERIES[1], width=2)))
    fig.add_vline(x=pd.Timestamp(cfg.backtest.in_sample_end), line=dict(color=MUTED, width=1, dash="dot"),
                  annotation_text="out-of-sample →", annotation_position="top right")
    fig.update_yaxes(title_text="Equity (₹)")
    st.subheader("Equity vs Nifty")
    st.plotly_chart(chart_layout(fig, 380), width="stretch")

    c1, c2 = st.columns(2)
    dd = drawdown(eq["equity"])
    fdd = go.Figure(go.Scatter(x=dd.index, y=dd, name="Drawdown", fill="tozeroy",
                               line=dict(color=SERIES[0], width=1.5)))
    fdd.update_yaxes(title_text="Drawdown %")
    c1.subheader("Drawdown")
    c1.plotly_chart(chart_layout(fdd, 300), width="stretch")
    if len(tr):
        fr = go.Figure(go.Histogram(x=tr["r_multiple"], xbins=dict(size=0.25), name="Trades",
                                    marker_color=SERIES[0]))
        fr.add_vline(x=0, line=dict(color=MUTED, width=1))
        fr.update_layout(bargap=0.08)
        fr.update_xaxes(title_text="R multiple per trade")
        fr.update_yaxes(title_text="Trades")
        c2.subheader("R-multiple distribution")
        c2.plotly_chart(chart_layout(fr, 300), width="stretch")

    st.subheader("Yearly returns")
    yr = yearly_returns(eq).round(1)
    st.dataframe(yr.rename(columns={"strategy_pct": "strategy %", "nifty_pct": "Nifty %",
                                    "trades_open_days_pct": "days with positions %"}),
                 hide_index=True, width="stretch")
    st.subheader(f"Trades ({len(tr)})")
    st.dataframe(tr.round(2), hide_index=True, width="stretch")
    st.subheader("Read this before trusting the numbers")
    for n in HONESTY_NOTES + ["Results-date filters are ignored in backtests (no free history of results dates)."]:
        st.markdown(f"- {n}")


def page_journal() -> None:
    from swing_agent.metrics import trade_stats

    st.header("Journal (your real trades)")
    try:
        pf = build_portfolio(db.get_trades(conn()), cfg.account.capital)
    except PortfolioError as err:
        st.error(str(err))
        return
    if not pf.closed:
        st.info("No closed trades yet. Sold positions show up here with their P&L and R.")
        return
    df = pd.DataFrame([{
        "symbol": t.symbol, "entry_date": t.entry_date, "exit_date": t.exit_date, "qty": t.qty,
        "entry": t.entry_price, "exit": t.exit_price, "charges": t.fees, "pnl": t.pnl_net,
        "r_multiple": t.r_multiple, "bars_held": t.holding_days} for t in pf.closed])
    s = trade_stats(df)
    m = st.columns(5)
    m[0].metric("Closed trades", s["trades"])
    m[1].metric("Win rate", f"{s['win_rate_pct']:.0f}%")
    m[2].metric("Expectancy", "–" if pd.isna(s["expectancy_r"]) else f"{s['expectancy_r']:+.2f} R")
    m[3].metric("Net P&L", inr(df["pnl"].sum(), 0))
    m[4].metric("Profit factor", "∞" if s["profit_factor"] == float("inf") else f"{s['profit_factor']:.2f}")
    view = money_cols(df.rename(columns={"bars_held": "calendar days held", "pnl": "pnl (after charges)"}),
                      ["entry", "exit", "charges", "pnl (after charges)"])
    view["r_multiple"] = df["r_multiple"].round(2)
    st.dataframe(view, hide_index=True, width="stretch")


def page_events() -> None:
    st.header("Events")
    c = conn()
    st.caption("Add results dates for stocks, and RBI policy, Union Budget, Fed meetings etc. with symbol ALL. "
               "The scanner skips stocks with results within "
               f"{cfg.entry.avoid_results_within_days} trading days.")
    ev = get_events(c, start=date.today() - pd.Timedelta(days=30))
    st.dataframe(ev, hide_index=True, width="stretch")
    with st.form("add_event", clear_on_submit=True):
        c1, c2, c3, c4 = st.columns([1, 1, 1, 2])
        d = c1.date_input("Date", value=date.today())
        sym = c2.text_input("Symbol (or ALL)", value="ALL")
        t = c3.selectbox("Type", EVENT_TYPES)
        note = c4.text_input("Note")
        if st.form_submit_button("Add event"):
            try:
                new = add_event(c, d, sym, t, note)
                done(("success", "Added." if new else "Already in the calendar."))
            except EventError as err:
                st.error(str(err))
    c1, c2 = st.columns(2)
    if not ev.empty:
        eid = c1.selectbox("Delete event id", ev["id"].tolist())
        if c1.button("Delete event"):
            delete_event(c, int(eid))
            done(("success", f"Deleted event #{int(eid)}."))
    up = c2.file_uploader("Import CSV (date,symbol,type,note)", type="csv")
    if up is not None and c2.button("Import"):
        try:
            res = import_events(c, pd.read_csv(up, dtype=str, keep_default_na=False))
            done(("success", res.summary() if hasattr(res, "summary") else f"Imported {res[0]} event(s)."),
                 *[("warning", p) for p in res[1]])
        except EventError as err:
            c2.error(str(err))


def page_settings() -> None:
    from swing_agent.trading import set_cash_in_hand

    st.header("Settings")
    st.subheader("Your capital")
    st.caption("Enter the cash you have in hand to trade with (money not in any open position). Analyze sizes "
               "new buys from it; each buy you log takes its cost out of it and each sale puts the money back.")
    try:
        pf_now = build_portfolio(db.get_trades(conn()), cfg.account.capital)
    except PortfolioError:
        pf_now = None
    with st.form("capital_form"):
        c1, c2 = st.columns([3, 1])
        now = round(max(pf_now.available_cash, 0.0)) if pf_now else 0.0
        amount = c1.number_input("Cash in hand (₹)", min_value=0.0, value=float(now), step=1000.0, format="%.0f",
                                 key=f"cash_in_hand_{now:.0f}_{form_gen()}")
        if c2.form_submit_button("Save", width="stretch"):
            try:
                set_cash_in_hand(conn(), amount)
                done(("success", f"Saved. Cash in hand is now {inr(amount, 0)}. Analyze uses it straight away; "
                                 "click Re-scan in the sidebar to update today's signals."))
            except (ConfigError, TradeError, PortfolioError) as err:
                st.error(str(err))
    a = cfg.account
    try:
        pf = build_portfolio(db.get_trades(conn()), cfg.account.capital)
        m = st.columns(4)
        m[0].metric("Cash in hand", inr(pf.available_cash, 0))
        m[1].metric("Total capital", inr(pf.capital, 0), f"invested {inr(pf.invested, 0)}", delta_color="off")
        m[2].metric(f"Risk per trade ({a.risk_per_trade_pct:g}%)", inr(pf.capital * a.risk_per_trade_pct / 100, 0))
        m[3].metric(f"Max in one stock ({a.max_position_pct:g}%)", inr(pf.capital * a.max_position_pct / 100, 0))
        cash_warning(pf)
    except PortfolioError as err:
        st.error(str(err))
    st.divider()
    st.subheader("config.yaml")
    if db.database_url():
        st.caption("Online database: your capital is saved there, so the capital line below is not used. "
                   "Other settings come from config.yaml in the GitHub repository.")
    else:
        st.caption("Everything else is read-only here. Edit config.yaml in a text editor, then reload this page.")
    try:
        load_config()
        st.success("config.yaml is valid.")
    except ConfigError as err:
        st.error(str(err))
    st.code(DEFAULT_CONFIG_PATH.read_text(encoding="utf-8"), language="yaml")
    s = db.price_summary(conn())
    st.caption(f"Database: {db.DEFAULT_DB_PATH} · {len(s)} symbols · {int(s['bars'].sum()) if len(s) else 0} bars")


{"Today": page_today, "Analyze": page_analyze, "My positions": page_positions, "Chart": page_chart, "Backtest": page_backtest,
 "Journal": page_journal, "Events": page_events, "Settings": page_settings}[page]()
