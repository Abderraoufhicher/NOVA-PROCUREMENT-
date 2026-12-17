#!/usr/bin/env bash
# Create a verified database + uploads backup.
# Usage: deploy/backup.sh [backup-dir]
set -euo pipefail
cd "$(dirname "$0")/.."

BACKUP_DIR="${1:-./backups}"
RETENTION_DAYS="${BACKUP_RETENTION_DAYS:-30}"
mkdir -p "$BACKUP_DIR"
BACKUP_PATH="$(cd "$BACKUP_DIR" && pwd)"

if [ -f .env ]; then set -a; # shellcheck disable=SC1091
  . ./.env
  set +a
fi
DB="${POSTGRES_DB:-nova_procurement}"
USER_NAME="${POSTGRES_USER:-nova}"
STAMP="$(date +%Y%m%d-%H%M%S)"
OUT="$BACKUP_PATH/nova-procurement-$STAMP.sql.gz"
UPLOADS="$BACKUP_PATH/uploads-$STAMP.tar.gz"
trap 'rm -f "$OUT.tmp" "$UPLOADS.tmp"' EXIT

echo "[backup] dumping database '$DB' -> $OUT"
docker compose exec -T db pg_dump -U "$USER_NAME" -d "$DB" --clean --if-exists | gzip -9 > "$OUT.tmp"
gzip -t "$OUT.tmp"
mv "$OUT.tmp" "$OUT"
(cd "$BACKUP_PATH" && sha256sum "$(basename "$OUT")" > "$(basename "$OUT").sha256")

echo "[backup] archiving uploads volume"
docker compose run --rm -T --no-deps \
  -v "$BACKUP_PATH:/backup" \
  --entrypoint sh backend -c "tar -czf '/backup/uploads-$STAMP.tar.gz.tmp' -C /app/uploads ."
mv "$UPLOADS.tmp" "$UPLOADS"
tar -tzf "$UPLOADS" >/dev/null
(cd "$BACKUP_PATH" && sha256sum "$(basename "$UPLOADS")" > "$(basename "$UPLOADS").sha256")

echo "[backup] pruning backups older than $RETENTION_DAYS days"
find "$BACKUP_PATH" -type f \( -name 'nova-procurement-*.sql.gz*' -o -name 'uploads-*.tar.gz*' \) -mtime "+$RETENTION_DAYS" -delete

echo "[backup] verified database and uploads archives"
echo "[backup] database: $OUT ($(du -h "$OUT" | cut -f1))"
echo "[backup] uploads:  $UPLOADS ($(du -h "$UPLOADS" | cut -f1))"
echo "[backup] copy both archives and their .sha256 files off-server; encrypt them."
