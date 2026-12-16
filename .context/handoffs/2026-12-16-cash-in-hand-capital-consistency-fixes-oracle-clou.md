---
title: Cash-in-hand capital, consistency fixes, Oracle Cloud hosting files
author: nithinskumar866 (with AI assistant)
date: 2026-12-16T18:48:07
status: active
related_files:
  - deploy/oracle/README.md
  - deploy/oracle/setup.sh
  - deploy/oracle/update.sh
  - deploy/oracle/upload-data.ps1
commit: eb495e0
last_confirmed: 2026-12-16
---

## Goal

Make the dashboard's numbers consistent everywhere and host it for free on Oracle Cloud so it works without this PC.

## What's done

Committed fa87a82: about 30 consistency fixes (trade-log safety, live exit checks, stale-signal warnings, events import, run status), plus capital now means CASH IN HAND. Settings, `swing.py capital <cash>` and the Analyze what-if all take cash in hand; config.yaml stores the starting capital worked out by trading.cash_to_starting_capital (cash + invested - realised). My positions shows Cash in hand / Invested / Total capital. Committed eb495e0: deploy/oracle/ (setup.sh, update.sh, upload-data.ps1, README.md).

## Current state

Code is pushed. The Oracle server is not created yet: that's the user's job (account, card verification, VM, security-list ports 80/443). setup.sh has not been run on a real VM yet. The dashboard also runs locally on 0.0.0.0:8501.

## Files changed

No uncommitted changes.

## Decisions and why

The user chose free hosting only. Netlify/Vercel can't run Streamlit. Render free, Streamlit Cloud and HF Spaces wipe files, so the SQLite trade log would be lost. Oracle Always Free VM chosen. On the server: Caddy with basic_auth + automatic HTTPS on <ip-with-dashes>.sslip.io; Streamlit bound to 127.0.0.1; data in ~/tradeagent-data via SWING_AGENT_CONFIG/SWING_AGENT_DB, so git pull never touches it; systemd timer Mon-Fri 18:30 IST runs `swing.py run`. User's cash in hand set to ₹1,000 (config capital 6412.41).

## What was tried and didn't work

_(not filled in)_

## Tests passed / not run

The full pytest suite passes (about 216 tests). The deploy scripts were checked with bash -n only; they haven't run on a VM.

## Next step

The user creates the Oracle VM (Ubuntu 24.04, A1.Flex, Mumbai/Hyderabad), runs setup.sh via curl, then upload-data.ps1 from the PC. Help debug the first run (pip wheels on ARM, iptables, Caddy certificate).

## Risks and warnings

Yahoo may block downloads from cloud IPs. Oracle can reclaim idle Always Free VMs. sslip.io certificates share Let's Encrypt rate limits. Once the server is in use, trades logged on the PC aren't synced to it.
