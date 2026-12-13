#!/usr/bin/env bash
set -euo pipefail
DB="${1:-/var/lib/nbot/nbot.sqlite3}"
DEST="${2:-/var/backups/nbot}"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
mkdir -p "$DEST"
/opt/nbot/.venv/bin/python -m nbot --config /etc/nbot/config.toml --verify-db
/opt/nbot/.venv/bin/python - "$DB" "$DEST/nbot-$STAMP.sqlite3" <<'PY'
import sqlite3, sys
src = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True, timeout=10)
dst = sqlite3.connect(sys.argv[2])
try:
    src.backup(dst)
    result = dst.execute("PRAGMA integrity_check").fetchone()[0]
    if result != "ok":
        raise SystemExit(f"backup integrity check failed: {result}")
finally:
    dst.close()
    src.close()
PY
find "$DEST" -type f -name 'nbot-*.sqlite3' -mtime +14 -delete
