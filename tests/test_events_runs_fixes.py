"""Regression tests: event import validation/normalisation, CSV sync in `scan`, and failed re-runs."""

from datetime import date

import pandas as pd
import pytest

from swing_agent import db
from swing_agent.events import (
    EventError,
    add_event,
    get_events,
    import_events,
    results_dates_by_symbol,
    sync_events_csv,
)
from swing_agent.pipeline import daily
from test_pipeline import _cfg, _source


def _df(rows):
    return pd.DataFrame(rows, columns=["date", "symbol", "type", "note"], dtype=object)


# ---------------------------------------------------------------- bug 1: blank / invalid dates

def test_blank_date_rows_are_problems_not_stored(conn):
    res = import_events(conn, _df([[float("nan"), "TCS", "RESULTS", ""], ["", "INFY", "RESULTS", ""],
                                   ["2026-12-10", "WIPRO", "RESULTS", ""]]))
    added, problems = res
    assert added == 1 and len(problems) == 2
    assert "row 2" in problems[0] and "row 3" in problems[1]
    assert get_events(conn)["date"].tolist() == ["2026-12-10"]
    with pytest.raises(EventError, match="date"):
        add_event(conn, pd.NaT, "ALL", "RBI")


def test_csv_blank_date_reported_and_scan_lookup_survives(conn, tmp_path):
    p = tmp_path / "events.csv"
    p.write_text("date,symbol,type,note\n,TCS,RESULTS,x\n2026-12-10,INFY,RESULTS,\n", encoding="utf-8")
    added, problems = sync_events_csv(conn, p)
    assert added == 1 and len(problems) == 1 and "row 2" in problems[0]
    assert results_dates_by_symbol(conn) == {"INFY": [date(2026, 12, 10)]}


def test_reader_skips_bad_dates_already_in_db_and_sync_purges_them(conn, tmp_path, caplog):
    conn.execute("INSERT INTO events(date, symbol, type, note, source) VALUES ('NaT', 'TCS', 'RESULTS', '', 'manual')")
    conn.execute("INSERT INTO events(date, symbol, type, note, source) "
                 "VALUES ('2026-12-10', 'TCS', 'RESULTS', '', 'manual')")
    conn.commit()
    with caplog.at_level("WARNING"):
        assert results_dates_by_symbol(conn) == {"TCS": [date(2026, 12, 10)]}
    assert "NaT" in caplog.text
    sync_events_csv(conn, tmp_path / "events.csv")
    assert get_events(conn)["date"].tolist() == ["2026-12-10"]


# ---------------------------------------------------------------- bug 2: normalisation + duplicates

def test_import_normalises_symbol_and_day_first_dates(conn):
    res = import_events(conn, _df([
        ["10/12/2026", float("nan"), "RBI", ""],     # blank symbol → ALL; day-first → 10 Dec
        ["2026-12-11", "tcs.ns", "RESULTS", ""],
        ["12-12-2026", "INFY.BO", "results", ""],
        ["05.01.27", "HDFCBANK", "RESULTS", ""],
        ["2026-01-02", "ITC", "RESULTS", ""],        # ISO stays Y-M-D
    ]))
    assert res.added == 5 and res.problems == [] and res.duplicates == 0
    got = get_events(conn)[["date", "symbol"]].values.tolist()
    assert ["2026-12-10", "ALL"] in got
    assert ["2026-12-11", "TCS"] in got
    assert ["2026-12-12", "INFY"] in got
    assert ["2027-01-05", "HDFCBANK"] in got
    assert ["2026-01-02", "ITC"] in got
    assert "NAN" not in get_events(conn)["symbol"].tolist()


def test_invalid_day_first_date_is_a_problem(conn):
    added, problems = import_events(conn, _df([["31/02/2026", "TCS", "RESULTS", ""]]))
    assert added == 0 and len(problems) == 1 and "date" in problems[0]


def test_import_counts_duplicates_and_keeps_tuple_shape(conn):
    add_event(conn, "2026-12-10", "TCS", "RESULTS")
    res = import_events(conn, _df([["10/12/2026", "TCS.NS", "RESULTS", ""],
                                   ["2026-12-10", "TCS", "RESULTS", ""],
                                   ["2026-12-11", "TCS", "RESULTS", ""]]))
    added, problems = res
    assert (added, problems) == (1, []) and res == (1, [])
    assert res.duplicates == 2
    assert "skipped 2 duplicate(s)" in res.summary()


# ---------------------------------------------------------------- bug 3: scan uses events.csv

def test_scan_syncs_events_csv_like_run(conn, cfg, tmp_path):
    c = _cfg(cfg, tmp_path)
    src = _source()
    first = daily(conn, c, do_update=True, persist=False, source=src)
    rd = first.run_date
    (tmp_path / "events.csv").write_text(f"date,symbol,type,note\n{rd},ALL,RBI,policy\n,X,RBI,\n",
                                         encoding="utf-8")
    out = daily(conn, c, persist=False)
    assert out.events["type"].tolist() == ["RBI"]
    assert any("row 3" in w for w in out.data_warnings)
    assert {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in ("signals", "runs")} == \
        {"signals": 0, "runs": 0}


# ---------------------------------------------------------------- bug 4: failed re-run of the same date

def test_failed_rerun_keeps_previous_ok_result(conn, cfg, tmp_path, monkeypatch):
    c = _cfg(cfg, tmp_path)
    good = daily(conn, c, do_update=True, persist=True, source=_source(), reports_dir=tmp_path / "r")
    rd = good.run_date.isoformat()
    sig_before = conn.execute("SELECT id, symbol FROM signals").fetchall()
    assert sig_before and db.latest_ok_run_date(conn) == rd

    import swing_agent.pipeline as pl

    def boom(*a, **k):
        raise RuntimeError("sizing exploded")
    monkeypatch.setattr(pl, "size_signals", boom)
    with pytest.raises(RuntimeError):
        daily(conn, c, persist=True, reports_dir=tmp_path / "r")

    row = conn.execute("SELECT status, notes FROM runs WHERE run_date=?", (rd,)).fetchone()
    assert row["status"] == "OK" and "re-run failed" in row["notes"] and "exploded" in row["notes"]
    assert conn.execute("SELECT id, symbol FROM signals").fetchall() == sig_before
    assert db.latest_ok_run_date(conn) == rd
    assert db.latest_signal(conn, "AAA") is not None

    monkeypatch.undo()
    daily(conn, c, persist=True, reports_dir=tmp_path / "r")  # a later good re-run clears the note
    row = conn.execute("SELECT status, notes FROM runs WHERE run_date=?", (rd,)).fetchone()
    assert row["status"] == "OK" and row["notes"] is None


def test_first_run_failure_is_failed_and_latest_signal_ignores_it(conn):
    sig = {"symbol": "AAA", "setup": "X", "signal_close": 100, "buy_zone_low": 100, "buy_zone_high": 101,
           "stop": 95.0, "target": 115.0, "qty": 10, "risk_amount": 50, "rr": 2, "score": 1,
           "reasons_json": "[]", "warnings_json": "[]", "regime": "BULLISH", "status": "TAKE", "status_note": ""}
    db.start_run(conn, "2024-01-01", "t0")
    db.replace_run_outputs(conn, "2024-01-01", [sig], [])
    db.finish_run(conn, "2024-01-01", "t1", "OK", "2024-01-01", "BULLISH", None)
    db.start_run(conn, "2024-01-02", "t2")
    db.replace_run_outputs(conn, "2024-01-02", [sig | {"stop": 90.0}], [])
    db.fail_run(conn, "2024-01-02", "t3", "boom")

    assert conn.execute("SELECT status FROM runs WHERE run_date='2024-01-02'").fetchone()[0] == "FAILED"
    s = db.latest_signal(conn, "AAA")
    assert s["run_date"] == "2024-01-01" and s["stop"] == 95.0
    assert db.latest_ok_run_date(conn) == "2024-01-01"


def test_latest_ok_run_date_none_when_empty(conn):
    assert db.latest_ok_run_date(conn) is None
