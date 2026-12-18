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


# Run the whole suite against Postgres too:  SWING_AGENT_TEST_PG=postgresql://... pytest
# Every connection (including ones opened with an explicit SQLite path) then goes to an empty
# Postgres database, so the same tests check the online-database code path.
PG_TEST_URL = __import__("os").environ.get("SWING_AGENT_TEST_PG")


@pytest.fixture(autouse=True)
def _postgres_backend(monkeypatch):
    if not PG_TEST_URL:
        yield
        return
    import psycopg

    from swing_agent import pg

    pg.forget()
    with psycopg.connect(PG_TEST_URL, autocommit=True) as c:
        c.execute("DROP SCHEMA public CASCADE")
        c.execute("CREATE SCHEMA public")
    monkeypatch.setenv("SWING_AGENT_DATABASE_URL", PG_TEST_URL)
    real_connect = db.connect
    monkeypatch.setattr(db, "connect", lambda db_path=None: real_connect(None))
    yield
    pg.forget()
