#!/bin/bash
set -euo pipefail

PROJECT_DIR="/var/www/availsmart"
ENV_FILE="$PROJECT_DIR/.env"
BACKUP_DIR="/var/backups/availsmart"
DATE="$(date +"%Y%m%d_%H%M%S")"

if [ ! -f "$ENV_FILE" ]; then
    echo "Missing .env at $ENV_FILE" >&2
    exit 1
fi

get_env() {
    local key="$1" default="${2:-}" val=""
    val="$(grep -E "^${key}=" "$ENV_FILE" | tail -n 1 | cut -d'=' -f2- | tr -d '\r' || true)"
    val="${val#\"}" ; val="${val%\"}"
    val="${val#\'}" ; val="${val%\'}"
    printf '%s' "${val:-$default}"
}

DB_HOST="$(get_env DB_HOST 127.0.0.1)"
DB_PORT="$(get_env DB_PORT 3306)"
DB_USER="$(get_env DB_USER availsmart_user)"
DB_PASSWORD="$(get_env DB_PASSWORD)"
DB_NAME="$(get_env DB_NAME availsmart_prod_db)"

mkdir -p "$BACKUP_DIR"

# Export MariaDB/MySQL database safely
MYSQL_PWD="$DB_PASSWORD" mysqldump \
    -h "$DB_HOST" \
    -P "$DB_PORT" \
    -u "$DB_USER" \
    --single-transaction \
    --quick \
    "$DB_NAME" | gzip > "$BACKUP_DIR/availsmart_db_${DATE}.sql.gz"

# Archive uploaded media assets
tar -czf "$BACKUP_DIR/availsmart_media_${DATE}.tar.gz" -C "$PROJECT_DIR" media

# Keep only the last 14 days of backups
find "$BACKUP_DIR" -name "availsmart_*.gz" -mtime +14 -delete
