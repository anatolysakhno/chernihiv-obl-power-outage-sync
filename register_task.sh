#!/bin/sh
# Linux counterpart of register_task.ps1: a systemd user timer that runs outage_sync.py
# every N minutes (default 120) and shortly after boot/login. No root needed.
#   ./register_task.sh            # every 120 min
#   ./register_task.sh 30         # every 30 min
# Remove: systemctl --user disable --now outage-sync.timer
# Runs only while you are logged in, unless you enable lingering: loginctl enable-linger "$USER"
set -eu

MINUTES="${1:-120}"
DIR="$(cd "$(dirname "$0")" && pwd)"
PY="$DIR/.venv/bin/python"
[ -x "$PY" ] || PY="$(command -v python3)"
UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
mkdir -p "$UNIT_DIR"

cat > "$UNIT_DIR/outage-sync.service" <<EOF
[Unit]
Description=Push Chernihivoblenergo outages to Google Calendar
Wants=network-online.target
After=network-online.target

[Service]
Type=oneshot
WorkingDirectory=$DIR
ExecStart=$PY $DIR/outage_sync.py
TimeoutStartSec=5min
EOF

cat > "$UNIT_DIR/outage-sync.timer" <<EOF
[Unit]
Description=Run outage-sync every $MINUTES minutes

[Timer]
OnActiveSec=1min
OnBootSec=2min
OnUnitActiveSec=${MINUTES}min

[Install]
WantedBy=timers.target
EOF

systemctl --user daemon-reload
systemctl --user enable --now outage-sync.timer
echo "Registered outage-sync.timer - runs every $MINUTES min with $PY. Log: $DIR/outage_sync.log"
