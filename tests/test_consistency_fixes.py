"""Fixes from the full consistency test: trade-log safety, live dashboard values, stale forms."""

import re
from datetime import date, timedelta

import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

from conftest import ROOT
from swing_agent import db
from swing_agent.analyze import nse_sector
from swing_agent.exit_manager import HOLD, check_position
from swing_agent.portfolio import build_portfolio
from swing_agent.risk import NO_CASH, TOO_SMALL, position_size
from swing_agent.trading import TradeError, delete_trade, log_buy, log_sell, move_stop
from test_dashboard import demo_db  # noqa: F401  (pytest fixture)

D0 = date(2024, 1, 1)
TODAY = f"{date.today():%Y%m%d}"


def _prices(conn, symbol="AAA", close=110.0, days=10):
    idx = pd.bdate_range(D0, periods=days)
    db.upsert_prices(conn, symbol, pd.DataFrame({"date": idx, "open": close, "high": close * 1.01,
                                                 "low": close * 0.99, "close": close, "volume": 1000}))


def _pf(conn, cfg):
    return build_portfolio(db.get_trades(conn), cfg.account.capital)


# ---------------------------------------------------------------- trade log safety

def test_sell_checks_what_was_held_on_that_date_and_saves_nothing_if_wrong(conn, cfg):
    _prices(conn)
    log_buy(conn, cfg, "AAA", 100, 20, D0, stop=95, fees=0)
    log_buy(conn, cfg, "AAA", 100, 10, D0 + timedelta(days=5), stop=95, fees=0)
    with pytest.raises(TradeError, match="held only 20"):
        log_sell(conn, cfg, "AAA", 105, 25, D0 + timedelta(days=2), fees=0)
    assert len(db.get_trades(conn)) == 2          # nothing saved
    _pf(conn, cfg)                                # log still consistent


def test_delete_buy_needed_by_a_later_sale_is_refused(conn, cfg):
    _prices(conn)
    b = log_buy(conn, cfg, "AAA", 100, 10, D0, stop=95, fees=0).trade_id
    s = log_sell(conn, cfg, "AAA", 105, 10, D0 + timedelta(days=1), fees=0).trade_id
    with pytest.raises(TradeError, match=f"#{s}"):
        delete_trade(conn, cfg, b)
    assert "Deleted" in delete_trade(conn, cfg, s)[0]
    assert "Deleted" in delete_trade(conn, cfg, b)[0]
    assert db.get_trades(conn).empty


def test_backdated_buy_that_would_rewrite_closed_trades_is_refused(conn, cfg):
    _prices(conn)
    log_buy(conn, cfg, "AAA", 100, 10, D0 + timedelta(days=3), stop=95, fees=0)
    log_sell(conn, cfg, "AAA", 105, 10, D0 + timedelta(days=4), fees=0)
    with pytest.raises(TradeError, match="change trades you already closed"):
        log_buy(conn, cfg, "AAA", 90, 10, D0, stop=85, fees=0)
    log_buy(conn, cfg, "AAA", 90, 10, D0 + timedelta(days=5), stop=85, fees=0)   # after the sale: fine


@pytest.mark.parametrize("kwargs, match", [
    (dict(symbol=" "), "Enter a symbol"),
    (dict(symbol="NOPRICES"), "No price data"),
    (dict(target=99.0), "Target"),
    (dict(trade_date=date.today() + timedelta(days=1)), "future"),
    (dict(fees=-1.0), "negative"),
])
def test_buy_input_checks(conn, cfg, kwargs, match):
    _prices(conn)
    args = dict(symbol="AAA", price=100.0, qty=1, trade_date=D0, stop=95.0) | kwargs
    with pytest.raises(TradeError, match=match):
        log_buy(conn, cfg, **args)
    assert db.get_trades(conn).empty


def test_buy_over_position_limit_warns(conn, cfg):
    cfg.account.max_open_positions = 1
    for s in ("AAA", "BBB"):
        _prices(conn, s)
    log_buy(conn, cfg, "AAA", 100, 1, D0, stop=95, fees=0)
    res = log_buy(conn, cfg, "BBB", 100, 1, D0, stop=95, fees=0)
    assert any("open positions" in m for m in res.messages)


def test_move_stop_rules(conn, cfg):
    _prices(conn, close=110.0)
    log_buy(conn, cfg, "AAA", 100, 10, D0, stop=95, target=130, fees=0)
    with pytest.raises(TradeError, match="below the stop you started with"):
        move_stop(conn, cfg, "AAA", 90)
    with pytest.raises(TradeError, match="latest close"):
        move_stop(conn, cfg, "AAA", 111)
    move_stop(conn, cfg, "AAA", 100)
    assert _pf(conn, cfg).positions["AAA"].stop == 100


def test_buying_more_keeps_one_stop_and_target(conn, cfg):
    _prices(conn, close=110.0)
    log_buy(conn, cfg, "AAA", 100, 10, D0, stop=95, target=130, fees=0)
    move_stop(conn, cfg, "AAA", 100)
    log_buy(conn, cfg, "AAA", 105, 5, D0 + timedelta(days=1), fees=0)        # no stop given: keep the moved one
    pos = _pf(conn, cfg).positions["AAA"]
    assert (pos.stop, pos.target) == (100, 130)
    res = log_buy(conn, cfg, "AAA", 106, 5, D0 + timedelta(days=2), stop=101, fees=0)   # given: whole position
    pos = _pf(conn, cfg).positions["AAA"]
    assert all(l.stop == 101 for l in pos.lots) and pos.target == pytest.approx(106 + 2 * 5)
    assert any("whole AAA position" in m for m in res.messages)


def test_dashboard_buy_keeps_signal_link(conn, cfg):
    _prices(conn)
    tid = log_buy(conn, cfg, "AAA", 100, 1, D0, stop=95, fees=0, signal_id=7).trade_id
    assert int(db.get_trades(conn).set_index("id").at[tid, "signal_id"]) == 7


def test_exit_check_waits_for_a_bar_after_the_buy(conn, cfg):
    _prices(conn, close=110.0)
    last = db.last_price_date(conn, "AAA")
    log_buy(conn, cfg, "AAA", 120, 1, last, stop=115, fees=0)     # the last bar's low (108.9) is below the stop
    pos = _pf(conn, cfg).positions["AAA"]
    frame = db.get_prices(conn, "AAA").assign(ema_exit=100.0)
    s = check_position(pos, frame, last, cfg)
    assert s.action == HOLD and any("No trading day since the buy" in n for n in s.notes)


def test_sizing_says_cash_when_cash_is_the_limit(cfg):
    assert position_size(100, 95, 100_000, 50, cfg).reason == NO_CASH
    assert position_size(10_000, 8_500, 100_000, 100_000, cfg).reason == TOO_SMALL


def test_yahoo_sectors_map_to_nse_names():
    assert nse_sector("Basic Materials", "Steel") == "Metals & Mining"
    assert nse_sector("Basic Materials", "Other Industrial Metals & Mining") == "Metals & Mining"
    assert nse_sector("Technology", "") == "Information Technology"
    assert nse_sector(None) == "Unknown"


# ---------------------------------------------------------------- dashboard flows

def _app(page, run=True):
    at = AppTest.from_file(str(ROOT / "app.py"), default_timeout=90)
    at.session_state["page"] = page
    return at.run() if run else at


def _trades():
    return db.get_trades(db.connect())


def _metric(at, label):
    return next(m.value for m in at.metric if m.label == label)


def _submit(at, label):
    return next(b for b in at.button if b.label == label).click().run()


def test_sell_form_follows_the_chosen_symbol(demo_db):
    conn = db.connect()
    last = db.last_price_date(conn, "AAA")
    from swing_agent.config import load_config
    log_buy(conn, load_config(), "AAA", 1000.0, 4, last - timedelta(days=10), stop=950.0)
    at = _app("My positions")
    at.selectbox(key="sell_sym").set_value("AAA").run()
    at.number_input(key=f"sq_AAA_0_{TODAY}").set_value(1)
    at = _submit(at, "Save sell of AAA")
    assert not at.exception
    sell = _trades().iloc[-1]
    assert (sell["symbol"], sell["side"], int(sell["qty"])) == ("AAA", "SELL", 1)
    assert sell["price"] == pytest.approx(float(db.get_prices(conn, "AAA")["close"].iloc[-1]))


def test_positions_numbers_update_right_after_a_sell(demo_db):
    at = _app("My positions")
    cash_before = _metric(at, "Cash in hand")
    at = _submit(at, "Save sell of BBB")
    assert not at.exception
    assert _metric(at, "Cash in hand") != cash_before                     # same render, no extra click
    assert not any(b.label == "Save sell of BBB" for b in at.button)   # BBB is gone
    assert any("Logged SELL" in s.value for s in at.success)


def test_buy_form_resets_after_save_so_a_second_click_cannot_duplicate(demo_db):
    at = _app("My positions")
    conn = db.connect()
    last = db.last_price_date(conn, "BBB")
    sfx = f"positions_0_{TODAY}_manual____"
    at.text_input(key=f"bsym_{sfx}").set_value("BBB")
    at.number_input(key=f"bpx_{sfx}").set_value(900.0)
    at.number_input(key=f"bq_{sfx}").set_value(2)
    at.number_input(key=f"bst_{sfx}").set_value(850.0)
    at.date_input(key=f"bd_{sfx}").set_value(last)
    n = len(_trades())
    at = _submit(at, "Save buy")
    assert not at.exception and len(_trades()) == n + 1
    new_sfx = f"positions_1_{TODAY}_manual____"
    assert at.number_input(key=f"bq_{new_sfx}").value == 0          # a fresh, empty form


def test_broken_trade_log_can_still_be_repaired_from_the_dashboard(demo_db):
    conn = db.connect()
    bad = db.insert_trade(conn, "BBB", "SELL", "2000-01-01", 1.0, 99, 0.0)   # sells before any buy
    at = _app("My positions")
    assert any("inconsistent" in e.value for e in at.error)
    at.selectbox(key=f"del_trade_0_{TODAY}").set_value(bad).run()
    at = _submit(at, "Delete this trade")
    assert not at.exception and bad not in set(_trades()["id"])
    assert any(m.label == "Cash in hand" for m in at.metric)                # page works again
    for page in ("Chart", "Analyze", "Today"):
        db.insert_trade(conn, "BBB", "SELL", "2000-01-01", 1.0, 99, 0.0)
        assert not _app(page).exception, page                      # friendly error, no traceback
        conn.execute("DELETE FROM trades WHERE date='2000-01-01'")
        conn.commit()


def test_today_flags_signals_changed_since_the_scan(demo_db):
    sym = db.connect().execute("SELECT symbol FROM signals WHERE status='TAKE'").fetchone()[0]
    conn = db.connect()
    from swing_agent.config import load_config
    log_buy(conn, load_config(), sym, 1000.0, 1, db.last_price_date(conn, sym), stop=900.0)
    at = _app("Today")
    assert any("things changed since" in w.value and sym in w.value for w in at.warning)
    assert not any((b.key or "").startswith("logbuy_") for b in at.button)   # no buy button for a held stock


def test_settings_save_shows_new_numbers_in_the_same_render(demo_db, tmp_path, monkeypatch):
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text((ROOT / "config.yaml").read_text(encoding="utf-8"), encoding="utf-8")
    import swing_agent.config as config_mod

    # set_capital/load_config look the path up at call time, so this keeps the real config.yaml untouched
    monkeypatch.setattr(config_mod, "DEFAULT_CONFIG_PATH", cfg_path)
    at = _app("Settings")
    at.number_input[0].set_value(123456)
    at = _submit(at, "Save")
    assert not at.exception
    assert _metric(at, "Cash in hand") == "₹1,23,456"


def _own_config(tmp_path, monkeypatch, capital=None):
    import swing_agent.config as config_mod

    text = (ROOT / "config.yaml").read_text(encoding="utf-8")
    if capital is not None:
        text = re.sub(r"(?m)^(\s*capital:\s*)[0-9.]+", rf"\g<1>{capital}", text, count=1)
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(text, encoding="utf-8")
    monkeypatch.setattr(config_mod, "DEFAULT_CONFIG_PATH", cfg_path)   # keeps the real config.yaml untouched
    return cfg_path


def test_settings_saves_cash_in_hand_and_buys_and_sells_change_it(demo_db, tmp_path, monkeypatch):
    _own_config(tmp_path, monkeypatch)
    at = _app("Settings")
    at.number_input[0].set_value(1000)               # the open BBB position (~₹4,500) stays on top of it
    at = _submit(at, "Save")
    assert not at.exception
    assert _metric(at, "Cash in hand") == "₹1,000"
    at = _app("My positions")
    invested = float(_metric(at, "Invested").strip("₹").replace(",", ""))
    assert _metric(at, "Cash in hand") == "₹1,000"
    assert float(_metric(at, "Total capital").strip("₹").replace(",", "")) == pytest.approx(1000 + invested, abs=1)
    at = _submit(at, "Save sell of BBB")             # selling puts the money back in hand
    assert float(_metric(at, "Cash in hand").strip("₹").replace(",", "")) > 1000
    assert _metric(at, "Invested") == "₹0"


def test_cash_in_hand_must_not_be_negative(demo_db, tmp_path, monkeypatch):
    from swing_agent.trading import set_cash_in_hand

    _own_config(tmp_path, monkeypatch)
    with pytest.raises(TradeError):
        set_cash_in_hand(db.connect(), -5)


def test_positions_page_explains_negative_cash(demo_db, tmp_path, monkeypatch):
    _own_config(tmp_path, monkeypatch, capital=1000)   # a hand-edited starting capital below what is invested
    at = _app("My positions")
    assert not at.exception
    assert _metric(at, "Cash in hand").startswith("-")
    assert any("Cash in hand is negative" in e.value for e in at.error)
