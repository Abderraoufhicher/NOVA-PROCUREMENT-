#!/usr/bin/env bash
# Create a verified, paired database + uploads backup.
# Usage: deploy/backup.sh [backup-dir]
set -euo pipefail
cd "$(dirname "$0")/.."

BACKUP_DIR="${1:-./backups}"
RETENTION_DAYS="${BACKUP_RETENTION_DAYS:-30}"
[[ "$RETENTION_DAYS" =~ ^[0-9]+$ ]] || { echo "[backup] invalid BACKUP_RETENTION_DAYS: $RETENTION_DAYS" >&2; exit 1; }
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
DB_TMP="$OUT.tmp"
UPLOADS_TMP="$UPLOADS.tmp"
DB_SUM_TMP="$OUT.sha256.tmp"
UPLOADS_SUM_TMP="$UPLOADS.sha256.tmp"
BACKEND_WAS_RUNNING=""
PUBLISHED=0

cleanup() {
  status=$?
  trap - EXIT INT TERM
  rm -f "$DB_TMP" "$UPLOADS_TMP" "$DB_SUM_TMP" "$UPLOADS_SUM_TMP"
  if [ "$PUBLISHED" != "1" ]; then
    rm -f "$OUT" "$UPLOADS" "$OUT.sha256" "$UPLOADS.sha256"
  fi
  if [ -n "$BACKEND_WAS_RUNNING" ]; then
    if ! docker compose start backend >/dev/null; then
      echo "[backup] ERROR: failed to restart backend after backup" >&2
      status=1
    fi
  fi
  exit "$status"
}
trap cleanup EXIT INT TERM

# Pause API writes so the database dump and uploads archive describe one quiescent state.
BACKEND_WAS_RUNNING="$(docker compose ps --status running -q backend)"
if [ -n "$BACKEND_WAS_RUNNING" ]; then
  echo "[backup] stopping backend briefly for a consistent database/uploads pair"
  docker compose stop backend
fi

echo "[backup] dumping database '$DB'"
docker compose exec -T db pg_dump -U "$USER_NAME" -d "$DB" --clean --if-exists | gzip -9 > "$DB_TMP"
gzip -t "$DB_TMP"
(cd "$BACKUP_PATH" && sha256sum "$(basename "$DB_TMP")" | awk -v name="$(basename "$OUT")" '{print $1 "  " name}' > "$(basename "$DB_SUM_TMP")")

echo "[backup] archiving uploads volume"
docker compose run --rm -T --no-deps \
  -v "$BACKUP_PATH:/backup" \
  --entrypoint sh backend -c "tar -czf '/backup/$(basename "$UPLOADS_TMP")' -C /app/uploads ."
tar -tzf "$UPLOADS_TMP" >/dev/null
(cd "$BACKUP_PATH" && sha256sum "$(basename "$UPLOADS_TMP")" | awk -v name="$(basename "$UPLOADS")" '{print $1 "  " name}' > "$(basename "$UPLOADS_SUM_TMP")")

# Publish only after both payloads and their checksums have passed validation.
mv "$DB_TMP" "$OUT"
mv "$UPLOADS_TMP" "$UPLOADS"
mv "$DB_SUM_TMP" "$OUT.sha256"
mv "$UPLOADS_SUM_TMP" "$UPLOADS.sha256"
PUBLISHED=1

echo "[backup] pruning complete backup sets older than $RETENTION_DAYS days"
find "$BACKUP_PATH" -type f \( -name 'nova-procurement-*.sql.gz' -o -name 'nova-procurement-*.sql.gz.sha256' -o -name 'uploads-*.tar.gz' -o -name 'uploads-*.tar.gz.sha256' \) -mtime "+$RETENTION_DAYS" -delete

echo "[backup] verified paired backup created"
echo "[backup] database: $OUT ($(du -h "$OUT" | cut -f1))"
echo "[backup] uploads:  $UPLOADS ($(du -h "$UPLOADS" | cut -f1))"
echo "[backup] checksums: $OUT.sha256 and $UPLOADS.sha256"
echo "[backup] copy both archives and checksum files off-server; encrypt them."
