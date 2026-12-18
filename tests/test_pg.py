"""The Postgres layer: SQL translation and row access (always), and live behaviour when a test
Postgres is given with SWING_AGENT_TEST_PG."""

import threading
from datetime import date

import numpy as np
import pytest

from conftest import PG_TEST_URL
from swing_agent import db
from swing_agent.pg import Row, _params, translate


def test_translate_placeholders_and_percent():
    assert translate("SELECT * FROM t WHERE a = ? AND b LIKE '50%?'", True) == \
        "SELECT * FROM t WHERE a = %s AND b LIKE '50%%?'"
    assert translate("SELECT '%'", False) == "SELECT '%'"


def test_params_become_what_sqlite_stored():
    assert _params([np.int64(3), np.float64(1.5), date(2024, 1, 2), None]) == [3, 1.5, "2024-01-02", None]


def test_row_reads_by_index_name_and_dict():
    r = Row((1, "AAA"), ["id", "symbol"])
    assert r[0] == 1 and r["symbol"] == "AAA" and dict(r) == {"id": 1, "symbol": "AAA"}
    assert tuple(r) == (1, "AAA")


live = pytest.mark.skipif(not PG_TEST_URL, reason="set SWING_AGENT_TEST_PG to a Postgres URL")


@live
def test_insert_returns_id_and_rollback_discards():
    c = db.connect()
    tid = db.insert_trade(c, "AAA", "BUY", "2024-01-01", 100.0, 5, 0.0, stop=95.0)
    assert isinstance(tid, int) and len(db.get_trades(c)) == 1
    c.execute("DELETE FROM trades")
    c.rollback()
    assert len(db.get_trades(c)) == 1


@live
def test_data_version_moves_on_every_commit():
    c = db.connect()
    v = db.data_version(c)
    db.set_setting(c, "x", "1")
    assert db.data_version(c) > v


@live
def test_another_thread_waits_for_an_open_write():
    c = db.connect()
    c.execute("INSERT INTO settings(key, value) VALUES ('a', '1')")   # opens a transaction
    seen = []
    t = threading.Thread(target=lambda: seen.append(db.get_setting(c, "a")))
    t.start()
    t.join(0.5)
    assert t.is_alive()                 # blocked: it must not read inside our transaction
    c.commit()
    t.join(5)
    assert seen == ["1"]


@live
def test_capital_is_saved_in_the_database(monkeypatch):
    from swing_agent.config import load_config, set_capital

    set_capital(7500)
    assert load_config().account.capital == 7500
    assert db.get_setting(db.connect(), "capital") == "7500.0"
