#!/usr/bin/env bash
# Get the latest code from GitHub and restart the dashboard. Your data in ~/tradeagent-data is not touched.
set -euo pipefail
APP="$HOME/tradeagent"
git -C "$APP" pull --ff-only
"$APP/.venv/bin/pip" install -q -r "$APP/requirements.txt"
sudo systemctl restart tradeagent.service
echo "Updated to $(git -C "$APP" log --oneline -1)"
