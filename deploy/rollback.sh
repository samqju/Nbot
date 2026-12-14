#!/usr/bin/env bash
# Restore the previous Nbot code and systemd units saved by deploy/upgrade.sh.
# The service is left stopped and disabled; database restoration is separate.
set -Eeuo pipefail

ROLLBACK_DIR="${1:?Usage: sudo bash deploy/rollback.sh /opt/nbot-rollback-TIMESTAMP /var/backups/nbot/units-TIMESTAMP}"
UNIT_BACKUP="${2:?Provide the matching saved unit directory}"
ROOT=/opt/nbot
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
UNITS=(
  nbot.service
  nbot-healthcheck.service
  nbot-healthcheck.timer
  nbot-alert@.service
  nbot-backup.service
  nbot-backup.timer
)

[[ $EUID -eq 0 ]] || { echo "Run with sudo/root." >&2; exit 1; }
[[ -d "$ROLLBACK_DIR" && -x "$ROLLBACK_DIR/.venv/bin/python" ]] || { echo "Rollback installation not found." >&2; exit 1; }
[[ -d "$UNIT_BACKUP/present" ]] || { echo "Matching systemd unit backup not found." >&2; exit 1; }

systemctl stop nbot.service >/dev/null 2>&1 || true
systemctl disable nbot.service nbot-healthcheck.timer >/dev/null 2>&1 || true
if [[ -e "$ROOT" ]]; then mv "$ROOT" "/opt/nbot-failed-$STAMP"; fi
mv "$ROLLBACK_DIR" "$ROOT"

for unit in "${UNITS[@]}"; do
  if [[ -f "$UNIT_BACKUP/present/$unit" ]]; then
    install -o root -g root -m 0644 "$UNIT_BACKUP/present/$unit" "/etc/systemd/system/$unit"
  else
    rm -f "/etc/systemd/system/$unit"
  fi
done
systemctl daemon-reload
echo "Previous Nbot code and systemd units restored."
echo "Service remains stopped and disabled. Review before explicitly starting it."
