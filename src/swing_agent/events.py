"""Event calendar: lookups used by the scanner and exit manager.

(CSV sync, CLI management and yfinance earnings dates arrive in milestone 6.)
"""

from __future__ import annotations

import logging
import re
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime

import numpy as np
import pandas as pd

from . import db

EVENT_TYPES = ("RESULTS", "RBI", "BUDGET", "FED", "ELECTION", "OTHER")

log = logging.getLogger(__name__)


def get_events(
    conn: sqlite3.Connection,
    start: date | None = None,
    end: date | None = None,
    types: tuple[str, ...] | None = None,
) -> pd.DataFrame:
    """Events between start and end (inclusive) as a DataFrame sorted by date."""
    sql = "SELECT id, date, symbol, type, note, source FROM events WHERE 1=1"
    params: list = []
    if start:
        sql += " AND date >= ?"
        params.append(str(start))
    if end:
        sql += " AND date <= ?"
        params.append(str(end))
    if types:
        sql += f" AND type IN ({','.join('?' * len(types))})"
        params.extend(types)
    return db.read_sql(conn, sql + " ORDER BY date, symbol", params)


def results_dates_by_symbol(conn: sqlite3.Connection) -> dict[str, list[date]]:
    """All known RESULTS dates per symbol (ascending)."""
    df = get_events(conn, types=("RESULTS",))
    out: dict[str, list[date]] = {}
    for sym, d in zip(df["symbol"], df["date"]):
        try:
            day = date.fromisoformat(str(d))
        except ValueError:  # e.g. 'NaT' stored by an older version: skip, don't crash the scan
            log.warning("Skipping %s RESULTS event with invalid date %r.", sym, d)
            continue
        out.setdefault(sym, []).append(day)
    return {k: sorted(set(v)) for k, v in out.items()}


@dataclass
class ResultsCheck:
    """Outcome of a 'results soon' lookup for one symbol."""

    next_date: date | None
    trading_days_away: int | None

    @property
    def unknown(self) -> bool:
        """True if no upcoming results date is known."""
        return self.next_date is None

    def within(self, days: int) -> bool:
        """True if results fall within ``days`` trading days (today counts as 0)."""
        return self.trading_days_away is not None and self.trading_days_away <= days


def check_results(dates: list[date] | None, asof: date) -> ResultsCheck:
    """Find the next results date on/after ``asof`` from a sorted list.

    Distance is counted in Mon–Fri days (no holiday calendar), so an exchange holiday
    in between is counted as a trading day; around holidays the count can be one high.
    """
    for d in dates or []:
        if d >= asof:
            return ResultsCheck(d, max(0, int(np.busday_count(asof, d))))
    return ResultsCheck(None, None)


# ---------------------------------------------------------------- editing

class EventError(Exception):
    """Raised for an invalid event entry."""


_ISO_RE = re.compile(r"\d{4}-\d{1,2}-\d{1,2}")
_DMY_RE = re.compile(r"(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{2}|\d{4})")


def _blank(v) -> bool:
    if v is None:
        return True
    try:
        if pd.isna(v):
            return True
    except (TypeError, ValueError):
        pass
    return isinstance(v, str) and not v.strip()


def _parse_event_date(d) -> date:
    """Parse an event date. ISO ``YYYY-MM-DD`` as is; ``D/M/Y`` (or ``D-M-Y``, ``D.M.Y``) day-first,
    as written in India. Raises EventError for blank or invalid dates (never returns NaT)."""
    bad = EventError(f"Bad event date {d!r}; use YYYY-MM-DD (or DD/MM/YYYY).")
    if _blank(d):
        raise EventError("Missing event date; use YYYY-MM-DD (or DD/MM/YYYY).")
    if isinstance(d, datetime):
        return d.date()
    if isinstance(d, date):
        return d
    s = str(d).strip()
    try:
        if _ISO_RE.fullmatch(s):
            y, m, dd = map(int, s.split("-"))
            return date(y, m, dd)
        m = _DMY_RE.fullmatch(s)
        if m:
            dd, mm, yy = m.groups()
            year = int(yy) + 2000 if len(yy) == 2 else int(yy)
            return date(year, int(mm), int(dd))
        ts = pd.Timestamp(s)  # e.g. "2026-12-05 00:00:00" or "5 Dec 2026"
    except (ValueError, TypeError, OverflowError):
        raise bad from None
    if pd.isna(ts):
        raise bad
    return ts.date()


def _clean_symbol(symbol) -> str:
    """Upper-case NSE symbol; blank → ALL; Yahoo suffixes (.NS / .BO) removed."""
    if _blank(symbol):
        return "ALL"
    sym = str(symbol).strip().upper()
    for suffix in (".NS", ".BO"):
        if sym.endswith(suffix) and len(sym) > len(suffix):
            sym = sym[: -len(suffix)]
    return sym or "ALL"


def _clean_event(d, symbol: str, etype: str) -> tuple[str, str, str]:
    day = _parse_event_date(d).isoformat()
    sym = _clean_symbol(symbol)
    t = "" if _blank(etype) else str(etype).strip().upper()
    if t not in EVENT_TYPES:
        raise EventError(f"Event type must be one of {', '.join(EVENT_TYPES)} (got {etype!r}).")
    return day, sym, t


def add_event(conn: sqlite3.Connection, d, symbol: str, etype: str, note: str = "",
              source: str = "manual") -> int | None:
    """Add one event; returns its id, or None if the same (date, symbol, type) already exists."""
    day, sym, t = _clean_event(d, symbol, etype)
    exists = conn.execute("SELECT id FROM events WHERE date=? AND symbol=? AND type=?", (day, sym, t)).fetchone()
    if exists:
        return None
    cur = conn.execute("INSERT INTO events(date, symbol, type, note, source) VALUES (?, ?, ?, ?, ?)",
                       (day, sym, t, note or "", source))
    conn.commit()
    return int(cur.lastrowid)


def delete_event(conn: sqlite3.Connection, event_id: int) -> bool:
    """Delete an event by id."""
    cur = conn.execute("DELETE FROM events WHERE id = ?", (event_id,))
    conn.commit()
    return cur.rowcount > 0


class ImportResult(tuple):
    """``(added, problems)`` (unpacks like the old 2-tuple) plus ``duplicates``: rows skipped
    because the same (date, symbol, type) was already in the calendar."""

    def __new__(cls, added: int, problems: list[str], duplicates: int = 0):
        obj = super().__new__(cls, (added, problems))
        obj.duplicates = duplicates
        return obj

    @property
    def added(self) -> int:
        return self[0]

    @property
    def problems(self) -> list[str]:
        return self[1]

    def summary(self) -> str:
        """One line, e.g. 'Imported 3 event(s); skipped 1 duplicate(s); 2 row(s) with problems.'"""
        msg = f"Imported {self.added} event(s)"
        if self.duplicates:
            msg += f"; skipped {self.duplicates} duplicate(s)"
        if self.problems:
            msg += f"; {len(self.problems)} row(s) with problems"
        return msg + "."


def import_events(conn: sqlite3.Connection, df: pd.DataFrame, source: str = "manual") -> ImportResult:
    """Import rows with columns date,symbol,type[,note].

    Returns ``(added, problems)`` with a ``.duplicates`` count. Rows with a blank or invalid
    date/type are reported in ``problems`` and never stored.
    """
    df = df.rename(columns={c: str(c).strip().lower() for c in df.columns})
    missing = [c for c in ("date", "symbol", "type") if c not in df.columns]
    if missing:
        raise EventError(f"Events CSV is missing columns: {missing}. Expected date,symbol,type,note.")
    added, dupes, problems = 0, 0, []
    for i, r in enumerate(df.itertuples(index=False), start=2):
        try:
            note = getattr(r, "note", "")
            note = "" if _blank(note) else str(note)
            if add_event(conn, r.date, r.symbol, r.type, note, source) is not None:
                added += 1
            else:
                dupes += 1
        except EventError as err:
            problems.append(f"row {i}: {err}")
    return ImportResult(added, problems, dupes)


# ---------------------------------------------------------------- CSV sync

EVENTS_CSV_HEADER = "date,symbol,type,note\n"


def purge_invalid_event_dates(conn: sqlite3.Connection) -> int:
    """Delete events whose date is not a YYYY-MM-DD string (e.g. 'NaT' from older imports)."""
    bad = [(i, d) for i, d in conn.execute("SELECT id, date FROM events")
           if not isinstance(d, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", d) or not _valid_iso(d)]
    if bad:
        conn.executemany("DELETE FROM events WHERE id = ?", [(i,) for i, _ in bad])
        conn.commit()
        log.warning("Removed %d event(s) with an invalid date: %s", len(bad), [d for _, d in bad][:5])
    return len(bad)


def _valid_iso(s: str) -> bool:
    try:
        date.fromisoformat(s)
        return True
    except ValueError:
        return False


def sync_events_csv(conn: sqlite3.Connection, path) -> ImportResult:
    """Make the DB's ``source='csv'`` events match ``data/events.csv`` exactly.

    Rows edited or removed in the CSV are updated/removed in the DB on the next sync.
    Creates an empty CSV (header only) if none exists.
    """
    from pathlib import Path

    path = Path(path)
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(EVENTS_CSV_HEADER, encoding="utf-8")
    try:
        df = pd.read_csv(path, dtype=str).dropna(how="all")
    except pd.errors.EmptyDataError:
        df = pd.DataFrame(columns=["date", "symbol", "type", "note"])
    conn.execute("DELETE FROM events WHERE source = 'csv'")
    conn.commit()
    purge_invalid_event_dates(conn)
    return import_events(conn, df, source="csv")


# ---------------------------------------------------------------- yfinance earnings (best effort)

IST_TZ = "Asia/Kolkata"


def _yf_earnings(symbol: str, limit: int = 6) -> list[date]:
    """Results dates for one NSE symbol from Yahoo, converted to Indian dates."""
    import yfinance as yf

    from .data_sources.yfinance_source import to_yf_symbol

    df = yf.Ticker(to_yf_symbol(symbol)).get_earnings_dates(limit=limit)
    if df is None or df.empty:
        return []
    idx = pd.DatetimeIndex(df.index)
    idx = idx.tz_convert(IST_TZ) if idx.tz is not None else idx
    return sorted({ts.date() for ts in idx})


def _marker_path(conn: sqlite3.Connection):
    from pathlib import Path

    if db.is_postgres(conn):
        return None
    row = conn.execute("PRAGMA database_list").fetchone()
    db_file = row[2] if row and row[2] else ""
    return Path(db_file).with_name(".earnings_fetched") if db_file else None


def refresh_earnings(
    conn: sqlite3.Connection,
    symbols: list[str],
    today: date | None = None,
    max_age_days: int = 7,
    force: bool = False,
    lookback_days: int = 30,
    fetch=None,
    update_marker: bool = True,
) -> str:
    """Best-effort refresh of RESULTS dates from Yahoo (``source='yfinance'``). Never raises.

    Runs at most every ``max_age_days`` unless ``force``. Keeps dates from
    ``lookback_days`` ago onwards. ``fetch`` is injectable for tests.
    """
    import logging
    import time as _time

    log = logging.getLogger(__name__)
    today = today or date.today()
    marker = _marker_path(conn)
    if marker is not None:
        saved = marker.read_text().strip() if marker.exists() else None
    else:   # online database: no file next to it, so keep the date in the settings table
        saved = db.get_setting(conn, "earnings_fetched") if db.is_postgres(conn) else None
    if not force and saved:
        try:
            last = date.fromisoformat(saved)
            if (today - last).days < max_age_days:
                return f"Results dates from Yahoo are fresh (fetched {last}); skipped."
        except ValueError:
            pass
    fetch = fetch or _yf_earnings
    cutoff = today - pd.Timedelta(days=lookback_days)
    got, failed = 0, []
    for i, sym in enumerate(symbols):
        try:
            dates = [d for d in fetch(sym) if d >= cutoff]
        except Exception as err:  # Yahoo is unofficial; never fail the run
            failed.append(sym)
            log.info("Earnings dates for %s unavailable: %s", sym, err)
            continue
        conn.execute("DELETE FROM events WHERE source='yfinance' AND symbol=? AND type='RESULTS'", (sym,))
        conn.commit()
        for d in dates:
            add_event(conn, d, sym, "RESULTS", "from Yahoo (verify on NSE)", source="yfinance")
        got += bool(dates)
        if fetch is _yf_earnings and i % 10 == 9:
            _time.sleep(1.0)  # polite throttling
    if update_marker and (got or not failed):
        if marker is not None:
            marker.write_text(today.isoformat())
        elif db.is_postgres(conn):
            db.set_setting(conn, "earnings_fetched", today.isoformat())
    msg = f"Results dates from Yahoo: {got}/{len(symbols)} symbols updated"
    return msg + (f"; {len(failed)} unavailable." if failed else ".")
