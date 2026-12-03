#!/usr/bin/env bash
set -euo pipefail

APP_DIR="${APP_DIR:-$HOME/django_hw}"
BACKUP_DIR="${BACKUP_DIR:-$HOME/backups}"
KEEP_DAYS="${KEEP_DAYS:-7}"
PYTHON_BIN="${PYTHON_BIN:-python3}"
STAMP="$(date +%Y%m%d-%H%M%S)"
TARGET="$BACKUP_DIR/$STAMP"

mkdir -p "$TARGET"
cd "$APP_DIR"

"$PYTHON_BIN" - "$APP_DIR/db.sqlite3" "$TARGET/db.sqlite3" <<'PY'
import sqlite3
import sys

source = sqlite3.connect(sys.argv[1])
target = sqlite3.connect(sys.argv[2])
try:
    with target:
        source.backup(target)
finally:
    target.close()
    source.close()
PY

if [[ -d "$APP_DIR/media" ]]; then
    tar -czf "$TARGET/media.tar.gz" -C "$APP_DIR" media
fi

find "$BACKUP_DIR" -mindepth 1 -maxdepth 1 -type d -mtime +"$KEEP_DAYS" -exec rm -rf {} +

echo "Бэкап готов: $TARGET"
