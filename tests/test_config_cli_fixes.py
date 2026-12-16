"""Regression tests: set_capital (hang, exponent values, non-finite values, invalid files) and
the CLI `trade list` / `capital` output."""

from __future__ import annotations

import threading
from types import SimpleNamespace

import pandas as pd
import pytest
import yaml

from conftest import ROOT
from swing_agent.config import ConfigError, load_config, parse_config, set_capital

BASE = (ROOT / "config.yaml").read_text(encoding="utf-8")


def _with_capital(tmp_path, value_text: str, name: str = "config.yaml"):
    """A copy of the project config whose account.capital line holds ``value_text``."""
    lines = BASE.split("\n")
    i = next(n for n, line in enumerate(lines) if line.lstrip().startswith("capital:"))
    lines[i] = f"  capital: {value_text}            # INR"
    p = tmp_path / name
    p.write_bytes("\n".join(lines).encode("utf-8"))
    return p


def _run_with_timeout(fn, seconds: float = 5.0):
    out: dict = {}

    def target():
        try:
            out["value"] = fn()
        except BaseException as err:  # noqa: BLE001
            out["error"] = err

    t = threading.Thread(target=target, daemon=True)
    t.start()
    t.join(seconds)
    assert not t.is_alive(), "set_capital did not finish (catastrophic backtracking?)"
    if "error" in out:
        raise out["error"]
    return out["value"]


# ---------------------------------------------------------------- bug 1: no hang

@pytest.mark.parametrize("current", ["'1000'", '"1000"', "inf", "-5", ".inf", "abc"])
def test_set_capital_does_not_hang_and_replaces_value(tmp_path, current):
    p = _with_capital(tmp_path, current)
    cfg = _run_with_timeout(lambda: set_capital(5000, p))
    assert cfg.account.capital == 5000
    text = p.read_text(encoding="utf-8")
    assert "  capital: 5000            # INR" in text
    assert load_config(p).account.capital == 5000


def test_set_capital_preserves_everything_else(tmp_path):
    p = _with_capital(tmp_path, "10000")
    before = p.read_text(encoding="utf-8")
    set_capital(25000, p)
    after = p.read_text(encoding="utf-8")
    assert after == before.replace("  capital: 10000 ", "  capital: 25000 ", 1)


def test_set_capital_keeps_crlf_line_endings(tmp_path):
    p = tmp_path / "config.yaml"
    p.write_bytes(BASE.replace("\n", "\r\n").encode("utf-8"))
    set_capital(7000, p)
    data = p.read_bytes()
    assert b"\r\n" in data and data.count(b"\n") == data.count(b"\r\n")
    assert load_config(p).account.capital == 7000


def test_set_capital_without_comment_and_with_other_capital_keys(tmp_path):
    # backtest.initial_capital must not be touched; a capital key outside account is ignored
    p = tmp_path / "config.yaml"
    text = BASE.replace(BASE[BASE.index("  capital:"):BASE.index("\n", BASE.index("  capital:"))],
                        "  capital: 1000", 1)
    p.write_text(text, encoding="utf-8")
    cfg = set_capital(1234.5, p)
    assert cfg.account.capital == 1234.5
    assert cfg.backtest.initial_capital == yaml.safe_load(BASE)["backtest"]["initial_capital"]
    assert "  capital: 1234.5\n" in p.read_text(encoding="utf-8")


# ---------------------------------------------------------------- bug 2: exponent values

@pytest.mark.parametrize("current", ["1.5e+5", "1.5E5", "1_000", "1e3", "'1.5e+5'"])
def test_set_capital_replaces_whole_numeric_token(tmp_path, current):
    p = _with_capital(tmp_path, current)
    set_capital(5000, p)
    text = p.read_text(encoding="utf-8")
    assert "  capital: 5000            # INR" in text
    assert "e+5" not in text.split("account:")[1].split("\n")[1]
    assert load_config(p).account.capital == 5000


# ---------------------------------------------------------------- bug 3: finite capital

@pytest.mark.parametrize("bad", [float("inf"), float("-inf"), float("nan")])
def test_set_capital_rejects_non_finite(tmp_path, bad):
    p = _with_capital(tmp_path, "10000")
    before = p.read_bytes()
    with pytest.raises(ConfigError):
        set_capital(bad, p)
    assert p.read_bytes() == before


@pytest.mark.parametrize("value", ["inf", ".inf", "nan", ".nan", "-5", "0"])
def test_config_rejects_bad_capital(value):
    raw = yaml.safe_load(BASE)
    raw["account"]["capital"] = yaml.safe_load(value) if value.startswith(".") else value
    with pytest.raises(ConfigError, match="account.capital"):
        parse_config(raw)


def test_small_positive_capital_is_accepted(tmp_path):
    p = _with_capital(tmp_path, "10000")
    assert set_capital(0.5, p).account.capital == 0.5
    assert load_config(p).account.capital == 0.5


# ---------------------------------------------------------------- bug 4: repair invalid config

def test_set_capital_repairs_invalid_capital(tmp_path):
    p = _with_capital(tmp_path, "-5")
    with pytest.raises(ConfigError):
        load_config(p)
    assert set_capital(8000, p).account.capital == 8000
    assert load_config(p).account.capital == 8000


def test_set_capital_does_not_write_when_result_invalid(tmp_path):
    # another section is broken: the new file would still be invalid, so nothing is written
    p = _with_capital(tmp_path, "10000")
    p.write_text(p.read_text(encoding="utf-8").replace("max_open_positions: 5", "max_open_positions: 0"),
                 encoding="utf-8")
    before = p.read_bytes()
    with pytest.raises(ConfigError, match="max_open_positions"):
        set_capital(5000, p)
    assert p.read_bytes() == before
    assert [f.name for f in tmp_path.iterdir()] == ["config.yaml"]   # no temp file left behind


def test_set_capital_zero_not_saved(tmp_path):
    p = _with_capital(tmp_path, "10000")
    before = p.read_bytes()
    with pytest.raises(ConfigError, match="account.capital"):
        set_capital(0, p)
    assert p.read_bytes() == before


# ---------------------------------------------------------------- CLI

@pytest.fixture
def swing(monkeypatch, tmp_path):
    import swing as swing_mod

    monkeypatch.setenv("SWING_AGENT_DB", str(tmp_path / "cli.db"))
    return swing_mod


def test_cli_capital_rejects_inf(swing, tmp_path, capsys):
    p = _with_capital(tmp_path, "10000")
    before = p.read_bytes()
    assert swing.main(["--config", str(p), "capital", "inf"]) == 1
    assert "finite" in capsys.readouterr().err
    assert p.read_bytes() == before


def test_cli_capital_fixes_invalid_config_and_prints_multiplier(swing, tmp_path, capsys):
    p = _with_capital(tmp_path, "-5")
    text = p.read_text(encoding="utf-8").replace("caution_risk_multiplier: 0.5", "caution_risk_multiplier: 0.25")
    p.write_text(text, encoding="utf-8")
    assert swing.main(["--config", str(p), "capital", "5000"]) == 0
    out = capsys.readouterr().out
    assert "× 0.25 in a CAUTION market" in out
    assert "half in a CAUTION" not in out
    assert load_config(p).account.capital == 5000


def test_cli_invalid_config_still_blocks_other_commands(swing, tmp_path, capsys):
    p = _with_capital(tmp_path, "-5")
    assert swing.main(["--config", str(p), "capital"]) == 1
    assert "account.capital" in capsys.readouterr().err


def test_cli_trade_list_handles_none_signal_id(swing, monkeypatch, tmp_path, capsys):
    from swing_agent import db, portfolio

    trades = pd.DataFrame({
        "id": [1, 2, 3], "date": ["2024-01-02", "2024-01-03", "2024-01-04"],
        "symbol": ["TCS", "TCS", "INFY"], "side": ["BUY", "SELL", "BUY"], "qty": [1, 1, 2],
        "price": [100.0, 110.0, 50.0], "stop": [95.0, None, float("nan")], "target": [None, None, 60.0],
        "fees": [1.0, None, 0.5], "signal_id": [None, 7, float("nan")],
    }, dtype=object)
    monkeypatch.setattr(db, "get_trades", lambda conn: trades)
    monkeypatch.setattr(portfolio, "build_portfolio", lambda t, cap: SimpleNamespace(
        positions={}, capital=cap, available_cash=cap, realised_pnl=0.0))
    p = _with_capital(tmp_path, "10000")
    assert swing.main(["--config", str(p), "trade", "list"]) == 0
    out = capsys.readouterr().out
    assert "TCS" in out and "INFY" in out and " 7" in out
    assert "None" not in out and "nan" not in out
