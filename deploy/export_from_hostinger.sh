#!/bin/bash
set -euo pipefail

# Read-only export helper to run on the legacy Hostinger shared server (u390470426)
# before migrating to the VPS. Creates a timestamped DB dump and media archive.

PROJECT_DIR="${1:-/home/u390470426/availsmart}"
ENV_FILE="$PROJECT_DIR/.env"
EXPORT_DIR="$HOME/availsmart_migration_$(date +"%Y%m%d_%H%M%S")"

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

DB_HOST="$(get_env DB_HOST localhost)"
DB_PORT="$(get_env DB_PORT 3306)"
DB_USER="$(get_env DB_USER)"
DB_PASSWORD="$(get_env DB_PASSWORD)"
DB_NAME="$(get_env DB_NAME)"

if [ -z "$DB_USER" ] || [ -z "$DB_NAME" ]; then
    echo "DB_USER or DB_NAME missing in $ENV_FILE" >&2
    exit 1
fi

mkdir -p "$EXPORT_DIR"

echo "1/2 Dumping MySQL database '${DB_NAME}'..."
# --no-tablespaces avoids PROCESS privilege errors on shared hosting
MYSQL_PWD="$DB_PASSWORD" mysqldump \
    -h "$DB_HOST" \
    -P "$DB_PORT" \
    -u "$DB_USER" \
    --single-transaction \
    --no-tablespaces \
    --quick \
    "$DB_NAME" | gzip > "$EXPORT_DIR/availsmart_db.sql.gz"

echo "2/2 Archiving media/ uploads..."
tar -czf "$EXPORT_DIR/availsmart_media.tar.gz" -C "$PROJECT_DIR" media

echo ""
echo "Export complete:"
ls -lh "$EXPORT_DIR"
echo ""
echo "Copy these files to your new VPS using scp:"
echo "  scp $EXPORT_DIR/availsmart_db.sql.gz $EXPORT_DIR/availsmart_media.tar.gz root@YOUR_VPS_IP:/tmp/"
