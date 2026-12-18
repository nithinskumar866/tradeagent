---
title: "Free hosting: Streamlit Cloud + Supabase + GitHub Actions"
author: nithinskumar866 (with AI assistant)
date: 2026-12-18T17:30:23
status: active
related_files:
  - .github/workflows/daily-scan.yml
  - app.py
  - deploy/streamlit-cloud/README.md
  - requirements.txt
  - scripts/copy_to_postgres.py
  - src/swing_agent/analyze.py
  - src/swing_agent/config.py
  - src/swing_agent/db.py
  - src/swing_agent/events.py
  - src/swing_agent/pg.py
  - src/swing_agent/pipeline.py
  - swing.py
  - tests/conftest.py
  - tests/test_analyze.py
  - tests/test_db_and_watchlist.py
  - tests/test_pg.py
  - tests/test_portfolio_trading.py
commit: "7e63709"
last_confirmed: 2026-12-18
---

## Goal

Host the dashboard free with no card: Streamlit Community Cloud for the app, Supabase Postgres for data, GitHub Actions for the daily scan.

## What's done

Commit 7e63709. SWING_AGENT_DATABASE_URL switches to Postgres via src/swing_agent/pg.py, a sqlite3-compatible wrapper: ? → %s, RETURNING id for lastrowid, Row by index or name, one shared connection, and a write transaction owns the connection until commit. Portable SQL (ON CONFLICT instead of INSERT OR REPLACE/IGNORE). On Postgres, these are saved in the settings table: capital, watchlist_extra, earnings_fetched and data_version (the dashboard cache key). RLS is enabled with no policies. The dashboard asks for APP_PASSWORD. Added scripts/copy_to_postgres.py, .github/workflows/daily-scan.yml and deploy/streamlit-cloud/README.md.

## Current state

Code is pushed. The user still has to create the Supabase project, run copy_to_postgres.py, add the GitHub secret, and deploy on share.streamlit.io with secrets. Until the secret is added, the scheduled workflow fails on weekdays.

## Files changed

No uncommitted changes.

## Decisions and why

Recommend the Supabase US East region: Streamlit and GitHub servers are in the US, and a cold Today page makes about 42 queries. Keep SQLite as the default for local use and tests. The daily report goes to a log file, not the Actions log, because the repo is public. The Oracle files in deploy/oracle stay as an alternative.

## What was tried and didn't work

_(not filled in)_

## Tests passed / not run

219 passed, 4 skipped on SQLite and on Postgres (SWING_AGENT_TEST_PG with pgserver locally). All pages render against a Postgres copy of the real DB.

## Next step

Help the user through deploy/streamlit-cloud/README.md, then check the first Actions run and the first hosted page load.

## Risks and warnings

Yahoo may block downloads from cloud IPs. Supabase pauses free projects after 7 days idle. GitHub disables cron after 60 days without commits. Backtest reports on Streamlit Cloud are temporary. The real data showed PNB stop hit and CANBK trend exit as of 2026-12-17.
