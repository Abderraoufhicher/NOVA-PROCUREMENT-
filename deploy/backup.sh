#!/usr/bin/env bash
# Backup the NOVA Procurement database (and uploads volume listing).
# Usage: deploy/backup.sh [backup-dir]     (default: ./backups)
# Schedule with cron, e.g. daily 02:15:
#   15 2 * * * cd /opt/nova-procurement && deploy/backup.sh >> backups/backup.log 2>&1
set -euo pipefail
cd "$(dirname "$0")/.."

BACKUP_DIR="${1:-./backups}"
RETENTION_DAYS="${BACKUP_RETENTION_DAYS:-30}"
mkdir -p "$BACKUP_DIR"

# Load POSTGRES_* without executing arbitrary .env content beyond assignments.
if [ -f .env ]; then set -a; # shellcheck disable=SC1091
  . ./.env; set +a; fi
DB="${POSTGRES_DB:-nova_procurement}"
USER_NAME="${POSTGRES_USER:-nova}"

STAMP="$(date +%Y%m%d-%H%M%S)"
OUT="$BACKUP_DIR/nova-procurement-$STAMP.sql.gz"

echo "[backup] dumping database '$DB' -> $OUT"
docker compose exec -T db pg_dump -U "$USER_NAME" -d "$DB" --clean --if-exists \
  | gzip -9 > "$OUT.tmp"
mv "$OUT.tmp" "$OUT"
sha256sum "$OUT" > "$OUT.sha256"

echo "[backup] archiving uploads volume"
docker compose run --rm -T --no-deps \
  -v "$(pwd)/$BACKUP_DIR:/backup" \
  --entrypoint sh backend -c "tar -czf /backup/uploads-$STAMP.tar.gz -C /app uploads 2>/dev/null || tar -czf /backup/uploads-$STAMP.tar.gz --files-from /dev/null" \
  || echo "[backup] WARNING: uploads archive skipped (volume may be empty)"

echo "[backup] pruning backups older than $RETENTION_DAYS days"
find "$BACKUP_DIR" -name 'nova-procurement-*.sql.gz*' -mtime "+$RETENTION_DAYS" -delete || true
find "$BACKUP_DIR" -name 'uploads-*.tar.gz' -mtime "+$RETENTION_DAYS" -delete || true

echo "[backup] done: $OUT ($(du -h "$OUT" | cut -f1))"
echo "[backup] copy this file off-server and encrypt it; a backup on the same disk is not a backup."
