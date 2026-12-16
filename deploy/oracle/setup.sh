#!/usr/bin/env bash
# One-time setup of the swing-trading dashboard on an Oracle Cloud Always Free VM (Ubuntu 24.04).
#
#   curl -fsSL https://raw.githubusercontent.com/nithinskumar866/tradeagent/main/deploy/oracle/setup.sh | bash
#
# What it does:
#   - installs Python, git and Caddy; sets the clock to India time
#   - downloads the app to ~/tradeagent and its packages to ~/tradeagent/.venv
#   - keeps your data OUTSIDE the code, in ~/tradeagent-data (config.yaml, market.db), so updates never touch it
#   - runs the dashboard as a service (only reachable through Caddy, never directly)
#   - Caddy serves it on https://<your-ip>.sslip.io with a username and password
#   - runs the daily update + scan on weekdays at 18:30 IST
#   - opens ports 80 and 443 in the VM's own firewall
# Safe to run again: it updates what is there.
set -euo pipefail

REPO="https://github.com/nithinskumar866/tradeagent.git"
APP="$HOME/tradeagent"
DATA="$HOME/tradeagent-data"
USER_NAME="$(id -un)"

if [ "$(id -u)" = "0" ]; then echo "Run this as the normal 'ubuntu' user, not root."; exit 1; fi
. /etc/os-release
if [ "${VERSION_ID%%.*}" -lt 24 ]; then echo "Needs Ubuntu 24.04 or newer (Python 3.12). This is $PRETTY_NAME."; exit 1; fi

echo "==> Packages"
sudo apt-get update -qq
sudo apt-get install -y -qq python3-venv python3-dev git curl debian-keyring debian-archive-keyring apt-transport-https \
    iptables-persistent build-essential >/dev/null
if ! command -v caddy >/dev/null; then
  curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/gpg.key | sudo gpg --dearmor --yes -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
  curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt | sudo tee /etc/apt/sources.list.d/caddy-stable.list >/dev/null
  sudo apt-get update -qq && sudo apt-get install -y -qq caddy >/dev/null
fi
sudo timedatectl set-timezone Asia/Kolkata

echo "==> App code"
if [ -d "$APP/.git" ]; then git -C "$APP" pull --ff-only; else git clone -q "$REPO" "$APP"; fi
python3 -m venv "$APP/.venv"
"$APP/.venv/bin/pip" install -q --upgrade pip
"$APP/.venv/bin/pip" install -q -r "$APP/requirements.txt"
mkdir -p "$APP/logs" "$APP/reports" "$DATA"
[ -f "$DATA/config.yaml" ] || cp "$APP/config.yaml" "$DATA/config.yaml"

echo "==> Settings file for the services"
sudo tee /etc/tradeagent.env >/dev/null <<EOF
SWING_AGENT_CONFIG=$DATA/config.yaml
SWING_AGENT_DB=$DATA/market.db
SWING_AGENT_ALL_DB=$DATA/nse_all.db
SWING_AGENT_REPORTS=$APP/reports
PYTHONIOENCODING=utf-8
EOF

echo "==> Dashboard service"
sudo tee /etc/systemd/system/tradeagent.service >/dev/null <<EOF
[Unit]
Description=Swing trading dashboard (Streamlit)
After=network-online.target

[Service]
User=$USER_NAME
WorkingDirectory=$APP
EnvironmentFile=/etc/tradeagent.env
ExecStart=$APP/.venv/bin/python -m streamlit run app.py --server.address 127.0.0.1 --server.port 8501 --server.headless true --browser.gatherUsageStats false
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF

echo "==> Daily run (weekdays 18:30 IST)"
sudo tee /etc/systemd/system/tradeagent-daily.service >/dev/null <<EOF
[Unit]
Description=Swing agent daily update + scan

[Service]
Type=oneshot
User=$USER_NAME
WorkingDirectory=$APP
EnvironmentFile=/etc/tradeagent.env
ExecStart=$APP/.venv/bin/python swing.py run --log-file logs/scheduled_run.log
EOF
sudo tee /etc/systemd/system/tradeagent-daily.timer >/dev/null <<EOF
[Unit]
Description=Run the swing agent on weekdays at 18:30 IST

[Timer]
OnCalendar=Mon..Fri 18:30 Asia/Kolkata
Persistent=true

[Install]
WantedBy=timers.target
EOF

echo "==> Firewall on the VM (Oracle images block everything but SSH)"
for port in 80 443; do
  sudo iptables -C INPUT -p tcp --dport $port -j ACCEPT 2>/dev/null || sudo iptables -I INPUT -p tcp --dport $port -j ACCEPT
done
sudo netfilter-persistent save >/dev/null

echo "==> Login and HTTPS"
IP="$(curl -fsS https://ifconfig.me || curl -fsS https://api.ipify.org)"
HOST="${IP//./-}.sslip.io"
if ! sudo grep -q basic_auth /etc/caddy/Caddyfile 2>/dev/null; then
  read -rp "Dashboard username: " LOGIN </dev/tty
  while :; do
    read -rsp "Dashboard password (at least 10 characters): " PASS </dev/tty; echo
    [ ${#PASS} -ge 10 ] && break; echo "Too short."
  done
  HASH="$(caddy hash-password --plaintext "$PASS")"
  sudo tee /etc/caddy/Caddyfile >/dev/null <<EOF
$HOST {
	basic_auth {
		$LOGIN $HASH
	}
	reverse_proxy 127.0.0.1:8501
}
EOF
fi

sudo systemctl daemon-reload
sudo systemctl enable --now tradeagent.service tradeagent-daily.timer >/dev/null
sudo systemctl restart tradeagent.service caddy

echo
echo "Done. Open https://$HOST and sign in."
if [ ! -f "$DATA/market.db" ]; then
  echo "No market.db yet: copy yours from your PC (deploy/oracle/upload-data.ps1), or start fresh with:"
  echo "  cd $APP && set -a && . /etc/tradeagent.env && set +a && .venv/bin/python swing.py init"
fi
echo "Next daily run: $(systemctl show tradeagent-daily.timer -p NextElapseUSecRealtime --value)"
