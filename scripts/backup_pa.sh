#!/usr/bin/env bash
set -euo pipefail

APP_DIR="${APP_DIR:-$HOME/django_hw}"
BACKUP_DIR="${BACKUP_DIR:-$HOME/backups}"
KEEP_DAYS="${KEEP_DAYS:-7}"
PYTHON_BIN="${PYTHON_BIN:-python3}"
MEDIA_MODE="${BACKUP_MEDIA:-weekly}"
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

gzip -9 -f "$TARGET/db.sqlite3"

include_media=0
case "$MEDIA_MODE" in
    always|1|true|yes|on)
        include_media=1
        ;;
    weekly)
        if [[ "$(date +%u)" == "7" ]]; then
            include_media=1
        fi
        ;;
esac

if [[ "$include_media" == "1" && -d "$APP_DIR/media" ]]; then
    tar -czf "$BACKUP_DIR/media.tar.gz.tmp" -C "$APP_DIR" media
    mv "$BACKUP_DIR/media.tar.gz.tmp" "$BACKUP_DIR/media.tar.gz"
fi

find "$BACKUP_DIR" -mindepth 1 -maxdepth 1 -type d -mtime +"$KEEP_DAYS" -exec rm -rf {} +

echo "Бэкап готов: $TARGET"
