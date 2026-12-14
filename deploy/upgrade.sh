#!/usr/bin/env bash
# Controlled in-place promotion of an already tested Nbot source tree.
# Stops and disables the service; it deliberately does NOT start production.
set -Eeuo pipefail

SOURCE_DIR="${1:?Usage: sudo bash deploy/upgrade.sh /path/to/extracted/nbot-source}"
SOURCE_DIR="$(cd "$SOURCE_DIR" && pwd)"
ROOT=/opt/nbot
CONFIG=/etc/nbot/config.toml
BACKUPS=/var/backups/nbot
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
STAGE="/opt/nbot-stage-$STAMP"
ROLLBACK="/opt/nbot-rollback-$STAMP"
UNIT_BACKUP="$BACKUPS/units-$STAMP"
SWAPPED=0

UNITS=(
  nbot.service
  nbot-healthcheck.service
  nbot-healthcheck.timer
  nbot-alert@.service
  nbot-backup.service
  nbot-backup.timer
)

fail() { echo "ERROR: $*" >&2; exit 1; }

if [[ $EUID -ne 0 ]]; then fail "Run with sudo/root."; fi
command -v systemctl >/dev/null || fail "systemd is required."
[[ -d "$ROOT" && -x "$ROOT/.venv/bin/python" ]] || fail "Existing $ROOT installation not found."
[[ -f "$CONFIG" ]] || fail "Existing config $CONFIG not found."
[[ -f "$SOURCE_DIR/pyproject.toml" && -f "$SOURCE_DIR/deploy/nbot.service" ]] || fail "SOURCE_DIR is not a complete Nbot source tree."
[[ ! -e "$STAGE" && ! -e "$ROLLBACK" ]] || fail "A staging or rollback path already exists."
mkdir -p "$BACKUPS"

restore_after_failed_swap() {
  rc=$?
  set +e
  if [[ "$SWAPPED" -eq 1 ]]; then
    echo "Upgrade failed after promotion; restoring previous installation..." >&2
    systemctl stop nbot.service >/dev/null 2>&1 || true
    systemctl disable nbot.service nbot-healthcheck.timer >/dev/null 2>&1 || true
    if [[ -d "$ROOT" ]]; then mv "$ROOT" "/opt/nbot-failed-$STAMP"; fi
    if [[ -d "$ROLLBACK" ]]; then mv "$ROLLBACK" "$ROOT"; fi
    for unit in "${UNITS[@]}"; do
      if [[ -f "$UNIT_BACKUP/present/$unit" ]]; then
        install -o root -g root -m 0644 "$UNIT_BACKUP/present/$unit" "/etc/systemd/system/$unit"
      else
        rm -f "/etc/systemd/system/$unit"
      fi
    done
    systemctl daemon-reload || true
    echo "Previous code and unit files restored. Service remains stopped." >&2
  fi
  rm -rf "$STAGE"
  exit "$rc"
}
trap restore_after_failed_swap ERR

# Build and test the candidate separately while the existing service is untouched.
PYTHON_BIN=""
for candidate in python3.12 python3.11 python3; do
  if command -v "$candidate" >/dev/null 2>&1 &&
     "$candidate" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3,11) else 1)' 2>/dev/null; then
    PYTHON_BIN="$(command -v "$candidate")"
    break
  fi
done
[[ -n "$PYTHON_BIN" ]] || fail "Python 3.11+ is required."

mkdir -p "$STAGE"
tar -C "$SOURCE_DIR" --exclude=.git --exclude=.venv -cf - . | tar -C "$STAGE" -xf -
"$PYTHON_BIN" -m venv "$STAGE/.venv"
"$STAGE/.venv/bin/python" -m pip install --upgrade pip
"$STAGE/.venv/bin/python" -m pip install "$STAGE[test]"

echo "Running candidate unit tests..."
"$STAGE/.venv/bin/python" -m pytest -q "$STAGE/tests"
echo "Checking public Binance market-data connectivity..."
"$STAGE/.venv/bin/python" -m nbot --config "$CONFIG" --network-preflight

# Determine the configured DB path from the actual config; do not assume a default.
DB_PATH="$("$STAGE/.venv/bin/python" -c 'from nbot.runtime import load_config; print(load_config("'"$CONFIG"'").storage.sqlite_path)')"
[[ -n "$DB_PATH" ]] || fail "Could not resolve configured SQLite path."

echo "Stopping production service for a consistent backup..."
systemctl stop nbot.service
if systemctl is-active --quiet nbot.service; then fail "Nbot service is still active."; fi

if [[ -f "$DB_PATH" ]]; then
  BACKUP="$BACKUPS/nbot-before-upgrade-$STAMP.sqlite3"
  echo "Creating and verifying SQLite + evidence-chain backup: $BACKUP"
  "$STAGE/.venv/bin/python" -c 'from nbot.runtime import backup_database; import sys; backup_database(sys.argv[1], sys.argv[2])' "$DB_PATH" "$BACKUP"
  echo "Backup verified."
else
  echo "No database exists yet; first-run installation will create it."
fi

echo "Running offline preflight against the existing configuration/database..."
"$STAGE/.venv/bin/python" -m nbot --config "$CONFIG" --preflight

# Save exact current unit files, including which ones were absent.
mkdir -p "$UNIT_BACKUP/present"
for unit in "${UNITS[@]}"; do
  if [[ -f "/etc/systemd/system/$unit" ]]; then
    cp -a "/etc/systemd/system/$unit" "$UNIT_BACKUP/present/$unit"
  fi
done

# Promote by directory rename. Existing config and database remain outside ROOT.
mv "$ROOT" "$ROLLBACK"
SWAPPED=1
mv "$STAGE" "$ROOT"

# Python virtual environments contain absolute interpreter/script paths and
# must be refreshed after moving the staged directory into its final location.
"$PYTHON_BIN" -m venv --upgrade "$ROOT/.venv"
"$ROOT/.venv/bin/python" -m pip install "$ROOT[test]"

# The service runs as nbot, while promotion and pip installation run as root.
# Give the service group read/traverse access without granting it write access.
chown -R root:nbot "$ROOT"
chmod 0750 "$ROOT"

for unit in "${UNITS[@]}"; do
  install -o root -g root -m 0644 "$ROOT/deploy/$unit" "/etc/systemd/system/$unit"
done
systemctl daemon-reload

# Prevent accidental boot-start until the operator explicitly approves startup.
systemctl disable nbot.service >/dev/null 2>&1 || true
systemctl disable nbot-healthcheck.timer >/dev/null 2>&1 || true

echo "Verifying promoted installation and existing database as the service account..."
runuser -u nbot -- "$ROOT/.venv/bin/python" -m nbot --config "$CONFIG" --preflight
systemctl is-active --quiet nbot.service && fail "Service unexpectedly started."
SWAPPED=0
trap - ERR

echo
echo "UPGRADE STAGED SUCCESSFULLY."
echo "Production service is STOPPED and DISABLED."
echo "Rollback code: $ROLLBACK"
echo "Previous unit files: $UNIT_BACKUP"
echo "Database backup (if database existed): $BACKUPS/nbot-before-upgrade-$STAMP.sqlite3"
echo
echo "After reviewing the preflight result, explicitly start with:"
echo "  sudo systemctl enable --now nbot.service nbot-healthcheck.timer nbot-backup.timer"
