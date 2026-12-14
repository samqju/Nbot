#!/usr/bin/env bash
set -euo pipefail
DB="${1:-/var/lib/nbot/nbot.sqlite3}"
DEST="${2:-/var/backups/nbot}"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
mkdir -p "$DEST"
/opt/nbot/.venv/bin/python -m nbot --config /etc/nbot/config.toml --verify-db
/opt/nbot/.venv/bin/python -c 'from nbot.runtime import backup_database; import sys; backup_database(sys.argv[1], sys.argv[2])' "$DB" "$DEST/nbot-$STAMP.sqlite3"
find "$DEST" -type f -name 'nbot-*.sqlite3' -mtime +14 -delete
