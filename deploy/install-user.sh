#!/usr/bin/env bash
# Install Nbot under the current account without sudo or system-wide changes.
set -euo pipefail
SOURCE_DIR="${1:?source directory is required}"
BASE="$HOME/.local/share/nbot"
CONFIG="$HOME/.config/nbot"
STATE="$HOME/.local/state/nbot"
BACKUPS="$STATE/backups"
UNITS="$HOME/.config/systemd/user"
PYTHON_BIN="${PYTHON_BIN:-python3}"
"$PYTHON_BIN" -c 'import sys; assert sys.version_info >= (3,11), "Python 3.11+ required"'
for module in venv ensurepip; do "$PYTHON_BIN" -c "import $module" >/dev/null 2>&1 || { echo "Python module $module is missing. Install your distribution's Python venv package, then retry." >&2; exit 2; }; done
mkdir -p "$BASE" "$CONFIG" "$STATE" "$BACKUPS" "$UNITS"
# Copy source without touching user data/configuration.
tar -C "$SOURCE_DIR" --exclude=.git --exclude=.venv -cf - . | tar -C "$BASE" -xf -
if [[ ! -x "$BASE/.venv/bin/python" ]]; then "$PYTHON_BIN" -m venv "$BASE/.venv"; fi
"$BASE/.venv/bin/python" -m pip install --upgrade pip
"$BASE/.venv/bin/python" -m pip install "$BASE"
if [[ ! -f "$CONFIG/config.toml" ]]; then
  cp "$BASE/config/nbot.example.toml" "$CONFIG/config.toml"
  sed -i "s|/var/lib/nbot/nbot.sqlite3|$STATE/nbot.sqlite3|" "$CONFIG/config.toml"
  chmod 600 "$CONFIG/config.toml"
else
  echo "Keeping existing $CONFIG/config.toml"
fi
cat > "$UNITS/nbot.service" <<EOF
[Unit]
Description=Nbot public-data paper research service
After=network-online.target
Wants=network-online.target
[Service]
Type=simple
WorkingDirectory=$BASE
Environment=PYTHONUNBUFFERED=1
ExecStart=$BASE/.venv/bin/python -m nbot --config $CONFIG/config.toml --health-file $STATE/health.json
Restart=on-failure
RestartSec=15
TimeoutStopSec=30
[Install]
WantedBy=default.target
EOF
cat > "$UNITS/nbot-healthcheck.service" <<EOF
[Unit]
Description=Check Nbot heartbeat
[Service]
Type=oneshot
ExecStart=$BASE/.venv/bin/python -m nbot --check --health-file $STATE/health.json
EOF
cat > "$UNITS/nbot-healthcheck.timer" <<'EOF'
[Unit]
Description=Check Nbot heartbeat regularly
[Timer]
OnBootSec=2min
OnUnitActiveSec=2min
Unit=nbot-healthcheck.service
[Install]
WantedBy=timers.target
EOF
cat > "$UNITS/nbot-backup.service" <<EOF
[Unit]
Description=Verify and back up Nbot evidence database
[Service]
Type=oneshot
ExecStart=$BASE/.venv/bin/python -c "import sqlite3, pathlib, datetime; p=pathlib.Path('$STATE/nbot.sqlite3'); d=pathlib.Path('$BACKUPS'); d.mkdir(parents=True,exist_ok=True); s=sqlite3.connect('file:'+str(p)+'?mode=ro',uri=True); t=d/('nbot-'+datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%SZ')+'.sqlite3'); o=sqlite3.connect(t); s.backup(o); ok=o.execute('PRAGMA integrity_check').fetchone()[0]; o.close(); s.close(); assert ok=='ok', ok; [x.unlink() for x in d.glob('nbot-*.sqlite3') if x.stat().st_mtime < __import__('time').time()-14*86400]"
EOF
cat > "$UNITS/nbot-backup.timer" <<'EOF'
[Unit]
Description=Daily Nbot evidence backup
[Timer]
OnCalendar=daily
Persistent=true
RandomizedDelaySec=15m
Unit=nbot-backup.service
[Install]
WantedBy=timers.target
EOF
echo "Running one public-data observation and database preflight..."
"$BASE/.venv/bin/python" -m nbot --config "$CONFIG/config.toml" --health-file "$STATE/health.json" --once
"$BASE/.venv/bin/python" -m nbot --config "$CONFIG/config.toml" --verify-db
if ! command -v systemctl >/dev/null 2>&1 || ! systemctl --user show-environment >/dev/null 2>&1; then
  echo "Preflight passed, but this account has no active systemd user manager. Nbot is installed; ask the VPS administrator to enable user services or use system installation." >&2
  exit 3
fi
systemctl --user daemon-reload
systemctl --user enable --now nbot.service nbot-healthcheck.timer nbot-backup.timer
echo "User installation complete. Logs: journalctl --user -u nbot -f"
echo "Note: after logout/reboot, automatic operation requires systemd lingering for this account. System installation is recommended for an unattended VPS."
