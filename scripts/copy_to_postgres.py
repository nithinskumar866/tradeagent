"""Copy your local SQLite database (and saved capital) into the online Postgres database.

    set SWING_AGENT_DATABASE_URL=postgresql://...      (PowerShell: $env:SWING_AGENT_DATABASE_URL="...")
    .venv\\Scripts\\python scripts\\copy_to_postgres.py

Copies every table of data/market.db: prices, trades, signals, alerts, runs, events, symbols.
Refuses to run if the online database already has trades, unless you pass --replace (which
first empties it). Your local files are only read, never changed.
"""

from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import psycopg  # noqa: E402

from swing_agent import pg  # noqa: E402
from swing_agent.config import load_config  # noqa: E402

TABLES = ["symbols", "prices", "events", "signals", "trades", "alerts", "runs"]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--sqlite", default=str(ROOT / "data" / "market.db"), help="Local database to copy")
    ap.add_argument("--url", default=os.environ.get("SWING_AGENT_DATABASE_URL"), help="Postgres URL")
    ap.add_argument("--replace", action="store_true", help="Empty the online database first")
    args = ap.parse_args()
    if not args.url:
        print("Set SWING_AGENT_DATABASE_URL (or pass --url) to your Supabase connection string.")
        return 1
    src_path = Path(args.sqlite)
    if not src_path.exists():
        print(f"Not found: {src_path}")
        return 1

    # A consistent snapshot even if the dashboard is open.
    src = sqlite3.connect(":memory:")
    disk = sqlite3.connect(str(src_path))
    disk.backup(src)
    disk.close()
    capital = load_config(ROOT / "config.yaml").account.capital

    with psycopg.connect(args.url, prepare_threshold=None) as dst:
        for stmt in (s.strip() for s in pg.SCHEMA.split(";")):
            if stmt:
                dst.execute(stmt)
        has_trades = dst.execute("SELECT COUNT(*) FROM trades").fetchone()[0]
        if has_trades and not args.replace:
            print(f"The online database already has {has_trades} trades. Run again with --replace "
                  "to overwrite it with your local data.")
            return 1
        dst.execute("TRUNCATE " + ", ".join(TABLES))
        for table in TABLES:
            pg_cols = [r[0] for r in dst.execute(
                "SELECT column_name FROM information_schema.columns WHERE table_name = %s "
                "ORDER BY ordinal_position", (table,))]
            local_cols = [r[1] for r in src.execute(f"PRAGMA table_info({table})")]
            cols = [c for c in pg_cols if c in local_cols]
            rows = src.execute(f"SELECT {', '.join(cols)} FROM {table}").fetchall()
            with dst.cursor().copy(f"COPY {table} ({', '.join(cols)}) FROM STDIN") as cp:
                for r in rows:
                    cp.write_row(r)
            if "id" in cols:   # continue numbering after the copied ids
                dst.execute(f"SELECT setval(pg_get_serial_sequence('{table}', 'id'), "
                            f"COALESCE((SELECT MAX(id) FROM {table}), 0) + 1, false)")
            print(f"  {table:8} {len(rows):>8,} rows")
        dst.execute("INSERT INTO settings(key, value) VALUES ('capital', %s) "
                    "ON CONFLICT (key) DO UPDATE SET value = excluded.value", (repr(float(capital)),))
        dst.execute("UPDATE settings SET value = (COALESCE(value, '0')::bigint + 1)::text "
                    "WHERE key = 'data_version'")
    print(f"Done. Starting capital {capital:,.2f} saved online (your cash in hand stays the same).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
