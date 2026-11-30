from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))

from swing_agent import db  # noqa: E402
from swing_agent.config import load_config  # noqa: E402


@pytest.fixture
def cfg():
    """The project's config, with fixed ₹1,00,000 capital, 1% risk per trade and 20% max per stock
    so tests don't depend on your own settings."""
    c = load_config(ROOT / "config.yaml")
    c.account.capital = 100000
    c.account.risk_per_trade_pct = 1.0
    c.account.max_position_pct = 20
    return c


@pytest.fixture
def conn(tmp_path):
    """A fresh SQLite DB in a temp folder."""
    c = db.connect(tmp_path / "test.db")
    yield c
    c.close()
