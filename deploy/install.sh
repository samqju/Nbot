#!/usr/bin/env bash
# Install Nbot V6 from an already checked-out source tree.
# Prefer an installed modern interpreter over an older distro default.
set -euo pipefail
SOURCE_DIR="${1:-/opt/nbot}"
if [[ -n "${PYTHON_BIN:-}" ]]; then
  PYTHON_CANDIDATES=("$PYTHON_BIN")
else
  PYTHON_CANDIDATES=(python3.12 python3.11 python3)
fi
PYTHON_SELECTED=""
for candidate in "${PYTHON_CANDIDATES[@]}"; do
  if ! command -v "$candidate" >/dev/null 2>&1; then
    continue
  fi
  if "$candidate" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)' 2>/dev/null; then
    PYTHON_SELECTED="$(command -v "$candidate")"
    break
  fi
done
if [[ -z "$PYTHON_SELECTED" ]]; then
  echo "Python 3.11+ is required. Install python3.12 or python3.11, or set PYTHON_BIN to a supported interpreter." >&2
  exit 2
fi
PYTHON_BIN="$PYTHON_SELECTED"

if [[ $EUID -ne 0 ]]; then
  echo "Run this installer with sudo/root." >&2
  exit 2
fi
if [[ ! -f "$SOURCE_DIR/pyproject.toml" || ! -f "$SOURCE_DIR/config/nbot.example.toml" ]]; then
  echo "SOURCE_DIR must point to the checked-out Nbot repository." >&2
  exit 2
fi
"$PYTHON_BIN" -c 'import sys; assert sys.version_info >= (3, 11), "Python 3.11+ required"'

if ! id nbot >/dev/null 2>&1; then
  useradd --system --home /var/lib/nbot --shell /usr/sbin/nologin nbot
fi
install -d -o nbot -g nbot -m 0750 /var/lib/nbot
install -d -o root -g nbot -m 0750 /etc/nbot
install -d -o root -g root -m 0750 /var/backups/nbot

if [[ ! -x "$SOURCE_DIR/.venv/bin/python" ]]; then
  "$PYTHON_BIN" -m venv "$SOURCE_DIR/.venv"
fi
"$SOURCE_DIR/.venv/bin/python" -m pip install --upgrade pip
"$SOURCE_DIR/.venv/bin/python" -m pip install "$SOURCE_DIR"

# The systemd service runs as nbot; keep application files root-owned but
# readable/traversable by its group. The service must not modify its code.
chown -R root:nbot "$SOURCE_DIR"
chmod 0750 "$SOURCE_DIR"

if [[ ! -f /etc/nbot/config.toml ]]; then
  install -o root -g nbot -m 0640 "$SOURCE_DIR/config/nbot.example.toml" /etc/nbot/config.toml
else
  echo "Keeping existing /etc/nbot/config.toml; review it before continuing."
fi

for unit in nbot.service nbot-healthcheck.service nbot-healthcheck.timer nbot-alert@.service nbot-backup.service nbot-backup.timer; do
  install -o root -g root -m 0644 "$SOURCE_DIR/deploy/$unit" "/etc/systemd/system/$unit"
done

systemctl daemon-reload
echo "Running offline configuration and evidence-integrity preflight..."
runuser -u nbot -- "$SOURCE_DIR/.venv/bin/python" -m nbot --config /etc/nbot/config.toml --preflight
  runuser -u nbot -- "$SOURCE_DIR/.venv/bin/python" -m nbot --config /etc/nbot/config.toml --network-preflight

systemctl enable --now nbot.service
systemctl enable --now nbot-healthcheck.timer
systemctl enable --now nbot-backup.timer
echo "Install complete. Check: systemctl status nbot; journalctl -u nbot -n 100"
