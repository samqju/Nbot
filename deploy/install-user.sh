#!/usr/bin/env bash
# Install Nbot under the current account without sudo or system-wide changes.
set -euo pipefail
SOURCE_DIR="${1:?source directory is required}"
BASE="$HOME/.local/share/nbot"
CONFIG="$HOME/.config/nbot"
STATE="$HOME/.local/state/nbot"
BACKUPS="$STATE/backups"
UNITS="$HOME/.config/systemd/user"

if [[ $EUID -eq 0 ]]; then
  echo "Do not run user installation as root. Run the command without sudo." >&2
  exit 2
fi
for candidate in python3.12 python3.11 python3; do
  if command -v "$candidate" >/dev/null 2>&1 && "$candidate" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3,11) else 1)' 2>/dev/null; then
    PYTHON_BIN="$(command -v "$candidate")"
    break
  fi
done
if [[ -z "${PYTHON_BIN:-}" ]]; then
  echo "Python 3.11 or newer is required. Ask your VPS provider to install it, then retry." >&2
  exit 2
fi
for module in venv ensurepip; do
  "$PYTHON_BIN" -c "import $module" >/dev/null 2>&1 || {
    echo "Python module '$module' is missing. Ask your VPS provider to install the Python venv package." >&2
    exit 2
  }
done
for cmd in tar; do
  command -v "$cmd" >/dev/null 2>&1 || { echo "Required command '$cmd' is missing." >&2; exit 2; }
done

mkdir -p "$BASE" "$CONFIG" "$STATE" "$BACKUPS" "$UNITS"
# Update application files without touching the virtual environment, config, or evidence database.
tar -C "$SOURCE_DIR" --exclude=.git --exclude=.venv -cf - . | tar -C "$BASE" -xf -
if [[ ! -x "$BASE/.venv/bin/python" ]]; then
  "$PYTHON_BIN" -m venv "$BASE/.venv"
fi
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

echo "Checking configuration, public market-data access, and database..."
"$BASE/.venv/bin/python" -m nbot --config "$CONFIG/config.toml" --preflight
"$BASE/.venv/bin/python" -m nbot --config "$CONFIG/config.toml" --network-preflight
if [[ -f "$STATE/nbot.sqlite3" ]]; then
  "$BASE/.venv/bin/python" -m nbot --config "$CONFIG/config.toml" --verify-db
fi

if ! command -v systemctl >/dev/null 2>&1 || ! systemctl --user show-environment >/dev/null 2>&1; then
  echo "Preflight passed and Nbot is installed, but systemd user services are unavailable." >&2
  echo "Ask your VPS provider to enable a systemd user manager, or rerun using the system install command with administrator permission." >&2
  exit 3
fi
systemctl --user daemon-reload
systemctl --user enable --now nbot.service nbot-healthcheck.timer nbot-backup.timer
echo "Nbot user installation completed."
echo "Logs: journalctl --user -u nbot -f"
echo "For automatic operation after logout or reboot, the VPS administrator must enable systemd lingering for your account."
echo "Nbot uses public market data and simulated paper trades only; it does not place exchange orders."
